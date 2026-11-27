"""Razorpay webhooks: the data folder updates as payments happen, not only when you sync.

    closebook webhook --port 8766        listens on 127.0.0.1:8766

A separate, minimal server: it answers POST /razorpay/webhook and GET /healthz
and nothing else, so exposing it through a tunnel (cloudflared, ngrok) to give
Razorpay a public URL never exposes the books or the web app.

Each request:

    verify     X-Razorpay-Signature must equal HMAC-SHA256(raw body, webhook
               secret), compared in constant time. The secret is
               RAZORPAY_WEBHOOK_SECRET in .env (not the API key secret).
               Anything unsigned or wrongly signed is refused and not stored.
    once       x-razorpay-event-id and a hash of the body are recorded; Razorpay
               retries, and a repeat (or a replayed body under a new id) is
               acknowledged and ignored. Files are written under a lock that
               `closebook sync` and the web app share.
    apply      payment.*        the payment entity is merged into payments.json
               refund.*         (the payload carries the payment as well)
               settlement.processed  merged into settlements.json
               payment_link.*   the link's status in links.json
               Events arrive out of order: a payment never moves back from
               captured to authorized or failed, and refunds only grow.
    log        razorpay/webhooks.jsonl: event id, type, ids, outcome. Not the
               body, which holds the payer's email and phone.

What a webhook cannot give: which settlement paid which payment (Razorpay puts
that in the settlement recon report, not in the payment). `closebook sync`
still fetches recon; until then a settled payment shows AWAITING_SETTLEMENT.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .locks import folder_lock, write_atomic

MAX_BODY = 1024 * 1024
RANK = {"created": 0, "failed": 1, "authorized": 2, "captured": 3, "refunded": 4}
_lock = threading.Lock()


class WebhookError(RuntimeError):
    pass


def signature(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify(body: bytes, received: str, secret: str) -> bool:
    if not (secret and received):
        return False
    try:
        return hmac.compare_digest(signature(body, secret).encode(), received.strip().encode("ascii"))
    except (UnicodeEncodeError, TypeError):
        return False


def _items(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {it["id"]: it for it in raw.get("body", raw).get("items", []) if it.get("id")}


def _write(path: Path, items: dict[str, dict]) -> None:
    write_atomic(path, json.dumps({"items": list(items.values())}, indent=1))


def merge_payment(old: dict | None, new: dict) -> dict:
    """The later state wins, except that a payment never goes backwards."""
    if not old:
        return new
    if RANK.get(new.get("status"), 0) < RANK.get(old.get("status"), 0):
        keep = dict(old)
    else:
        keep = {**old, **new}
    keep["amount_refunded"] = max(int(old.get("amount_refunded") or 0), int(new.get("amount_refunded") or 0))
    return keep


def seen_events(folder: Path) -> set[str]:
    """Event ids and body hashes already applied. The event-id header is not covered by the
    signature, so a replayed body under a new id is caught by its hash."""
    p = folder / "webhooks.jsonl"
    if not p.exists():
        return set()
    out = set()
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            d = json.loads(line)
            out.update(x for x in (d.get("event_id"), d.get("body_sha256")) if x)
    return out


def recent(folder: Path, n: int = 10) -> list[dict]:
    p = folder / "webhooks.jsonl"
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()][-n:][::-1]


def handle(folder: Path, body: bytes, sig: str, event_id: str, secret: str) -> tuple[int, str]:
    """Verify, de-duplicate and apply one webhook. Returns (HTTP status, outcome)."""
    if not verify(body, sig, secret):
        return 400, "bad signature"
    try:
        ev = json.loads(body)
    except ValueError:
        return 400, "not JSON"
    kind = str(ev.get("event", ""))
    payload = ev.get("payload") or {}
    digest = hashlib.sha256(body).hexdigest()
    eid = event_id or f"{kind}:{ev.get('created_at', '')}:{digest[:16]}"
    with _lock, folder_lock(folder):
        seen = seen_events(folder)
        if eid in seen or digest in seen:
            return 200, "duplicate, ignored"
        ids, applied = [], []
        pay = (payload.get("payment") or {}).get("entity")
        if pay and pay.get("id") and not all(pay.get(k) is not None
                                             for k in ("currency", "amount", "created_at", "status")):
            applied.append("payment entity incomplete: not stored")
            pay = None
        if pay and pay.get("id"):
            path = folder / "payments.json"
            items = _items(path)
            items[pay["id"]] = merge_payment(items.get(pay["id"]), pay)
            _write(path, items)
            ids.append(pay["id"])
            applied.append(f"payment {items[pay['id']].get('status')}")
        setl = (payload.get("settlement") or {}).get("entity")
        if setl and setl.get("id"):
            path = folder / "settlements.json"
            items = _items(path)
            items[setl["id"]] = {**items.get(setl["id"], {}), **setl}
            _write(path, items)
            ids.append(setl["id"])
            applied.append("settlement")
        link = (payload.get("payment_link") or {}).get("entity")
        if link and link.get("id"):
            from .chase import PayLink, load, save
            links = load(folder.parent)
            for n, l in links.items():
                if l.link_id == link["id"] and link.get("status"):
                    links[n] = PayLink(**{**l.__dict__, "status": link["status"]})
                    applied.append(f"link {link['status']}")
            save(folder.parent, links)
            ids.append(link["id"])
        outcome = ", ".join(applied) or "not used by Closebook"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "webhooks.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event_id": eid, "body_sha256": digest, "event": kind, "ids": ids, "outcome": outcome,
                                "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}) + "\n")
    return 200, outcome


def secret_from_env(env_root: Path) -> str:
    import os
    p = Path(env_root) / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            if line.strip().startswith("RAZORPAY_WEBHOOK_SECRET="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")


def make_handler(folder: Path, secret: str):
    class H(BaseHTTPRequestHandler):
        def _send(self, code: int, text: str) -> None:
            data = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, "ok") if self.path == "/healthz" else self._send(404, "not found")

        def do_POST(self):
            if self.path != "/razorpay/webhook":
                return self._send(404, "not found")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > MAX_BODY:
                return self._send(413 if n > MAX_BODY else 400, "bad length")
            code, outcome = handle(folder, self.rfile.read(n), self.headers.get("X-Razorpay-Signature", ""),
                                   self.headers.get("x-razorpay-event-id", ""), secret)
            self._send(code, outcome)

        def log_message(self, *a):
            pass
    return H


def serve_webhook(data: Path, env_root: Path, host: str = "127.0.0.1", port: int = 8766) -> None:
    secret = secret_from_env(env_root)
    if not secret:
        raise WebhookError("no RAZORPAY_WEBHOOK_SECRET in .env: set the same secret you enter in "
                           "Razorpay Dashboard → Settings → Webhooks")
    folder = Path(data) / "razorpay"
    print(f"Closebook webhooks on http://{host}:{port}/razorpay/webhook (signature-checked; nothing else is served).\n"
          "Point a tunnel at this port and give Razorpay the public URL. Events: payment.captured, payment.failed,\n"
          "refund.processed, settlement.processed, payment_link.paid / cancelled / expired.")
    ThreadingHTTPServer((host, port), make_handler(folder, secret)).serve_forever()
