"""Pull a period from Razorpay into the data folder. Read-only: GET requests only.

    closebook sync --from 2026-10-01 --to 2026-11-30

Fetches every payment (paged, 100 at a time), every settlement, and the
settlement recon rows for each month touched, then merges them into
data/razorpay/ by id, so a re-run updates rather than duplicates. Backs off
on HTTP 429 (Razorpay test mode throttles quick successive calls).

Keys come from .env (RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET). Test and live keys
both work; the key mode is printed, never the secret. The data folder holds
your clients' payment details: keep it out of git (it is in .gitignore).
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

API = "https://api.razorpay.com"
PAGE = 100
Getter = Callable[[str], tuple[int, dict]]


class SyncError(RuntimeError):
    pass


def http_getter(key_id: str, secret: str, sleep=time.sleep) -> Getter:
    auth = base64.b64encode(f"{key_id}:{secret}".encode()).decode()

    def get(path: str) -> tuple[int, dict]:
        delay = 2.0
        for attempt in range(6):
            req = urllib.request.Request(API + path, headers={"Authorization": "Basic " + auth})
            try:
                with urllib.request.urlopen(req, timeout=45) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                try:
                    body = json.loads(e.read())
                except ValueError:
                    body = {}
                if e.code == 429 and attempt < 5:
                    sleep(delay)
                    delay *= 2
                    continue
                return e.code, body
            except urllib.error.URLError as e:
                raise SyncError(f"cannot reach Razorpay: {e.reason}")
        return 429, {}
    return get


IST = timezone(timedelta(hours=5, minutes=30))


def _ts(d: date, end: bool = False) -> int:
    """Start (or end) of the day in IST, where the books are kept."""
    t = datetime(d.year, d.month, d.day, tzinfo=IST)
    return int((t + timedelta(days=1) - timedelta(seconds=1)).timestamp() if end else t.timestamp())


def _paged(get: Getter, path: str, key: str = "items") -> list[dict]:
    out, skip = [], 0
    sep = "&" if "?" in path else "?"
    while True:
        status, body = get(f"{path}{sep}count={PAGE}&skip={skip}")
        if status == 401:
            raise SyncError("Razorpay rejected the keys (401): check RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET")
        if status != 200:
            desc = (body.get("error") or {}).get("description", "") if isinstance(body, dict) else ""
            raise SyncError(f"GET {path} failed: HTTP {status} {desc}".strip())
        items = body.get(key, []) or []
        out += items
        if len(items) < PAGE:
            return out
        skip += PAGE


def _months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def _merge(path: Path, items: list[dict], key: str) -> int:
    from .locks import folder_lock, write_atomic
    with folder_lock(path.parent):
        return _merge_locked(path, items, key, write_atomic)


def _merge_locked(path: Path, items: list[dict], key: str, write_atomic) -> int:
    existing = {}
    if path.exists():
        for it in json.loads(path.read_text(encoding="utf-8")).get("items", []):
            existing[it.get(key)] = it
    before = len(existing)
    for it in items:
        existing[it.get(key)] = it          # newer fetch wins (status, refunds, settlement)
    write_atomic(path, json.dumps({"items": list(existing.values())}, indent=1))
    return len(existing) - before


def sync(folder: Path, get: Getter, start: date, end: date, log=print) -> dict:
    if end < start:
        raise SyncError("--to is before --from")
    folder.mkdir(parents=True, exist_ok=True)
    window = f"from={_ts(start)}&to={_ts(end, True)}"
    payments = _paged(get, f"/v1/payments?{window}")
    log(f"payments: {len(payments)}")
    # Settlements land after the payments they pay out: look a fortnight past the window.
    settlements = _paged(get, f"/v1/settlements?from={_ts(start)}&to={_ts(end + timedelta(days=14), True)}")
    log(f"settlements: {len(settlements)}")
    recon: list[dict] = []
    for y, m in _months(start, end + timedelta(days=14)):
        rows = _paged(get, f"/v1/settlements/recon/combined?year={y}&month={m:02d}")
        recon += rows
    log(f"recon rows: {len(recon)}")
    added = {
        "payments": _merge(folder / "payments.json", payments, "id"),
        "settlements": _merge(folder / "settlements.json", settlements, "id"),
        "recon": _merge(folder / "recon.json", [r for r in recon if r.get("entity_id")], "entity_id"),
    }
    (folder / "last_sync.json").write_text(json.dumps({
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "from": start.isoformat(), "to": end.isoformat(),
        "fetched": {"payments": len(payments), "settlements": len(settlements), "recon": len(recon)},
        "new": added}, indent=2), encoding="utf-8")
    return added


def keys_from_env(root: Path) -> tuple[str, str]:
    env = {}
    p = root / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    import os
    kid = env.get("RAZORPAY_KEY_ID") or os.environ.get("RAZORPAY_KEY_ID", "")
    sec = env.get("RAZORPAY_KEY_SECRET") or os.environ.get("RAZORPAY_KEY_SECRET", "")
    if not kid or not sec:
        raise SyncError("no Razorpay keys: put RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET in .env")
    return kid, sec


def mode(key_id: str) -> str:
    return "TEST" if key_id.startswith("rzp_test_") else "LIVE" if key_id.startswith("rzp_live_") else "UNKNOWN"
