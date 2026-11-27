"""Chase with a payment link: the one thing Closebook writes to Razorpay, and only on a person's click.

For an open invoice (unpaid, or the balance of a partial payment) Closebook can
create a Razorpay Payment Link for exactly the open amount and put it in the
client draft. Nothing is sent: Razorpay is told not to SMS or email anyone,
and the draft still needs a person to approve and send it.

    reference_id   "<invoice>-<amount in minor units>". The same open amount
                   always gives the same reference, and Razorpay requires a
                   reference to be unique, so a double click, a retry or a
                   second device cannot create two links. When Razorpay refuses
                   a create, the link with that reference is looked up
                   (GET /v1/payment_links?reference_id=) and reused if still open;
                   a cancelled or expired one makes way for "<reference>-2".
    notes          invoice_number and client. Razorpay copies a link's notes
                   onto the payment (seen in test mode: notes.invoice_number
                   arrived on pay_U3y3020PEQ33lF), so the payment matches
                   REF_EXACT at the next sync and the invoice can close.
    live keys      refused unless config.json says "allow_live_links": true.
    record         data/razorpay/links.json, keyed by invoice. A link whose
                   invoice is no longer open is listed for cancelling, so a
                   client is never left holding a link for money already paid.

The demo has no keys: it records a simulated link on pay.example (a domain
reserved for examples, so it can never be mistaken for a real one), labelled
as simulated wherever it is shown.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Optional

from .locks import folder_lock, write_atomic
from .models import Books, CloseResult, Invoice
from .sync import API, SyncError

Caller = Callable[[str, str, Optional[dict]], tuple[int, dict]]   # (method, path, json body) -> (status, body)
OPEN_STATES = ("created", "partially_paid")


class ChaseError(RuntimeError):
    pass


@dataclass(frozen=True)
class PayLink:
    invoice: str
    link_id: str
    url: str
    currency: str
    amount: Decimal
    status: str
    reference: str
    created: str
    simulated: bool = False

    @property
    def open(self) -> bool:
        return self.status in OPEN_STATES


def http_caller(key_id: str, secret: str, sleep=time.sleep) -> Caller:
    auth = base64.b64encode(f"{key_id}:{secret}".encode()).decode()

    def call(method: str, path: str, body: Optional[dict] = None) -> tuple[int, dict]:
        delay = 2.0
        for attempt in range(6):
            req = urllib.request.Request(API + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": "Basic " + auth,
                                                  "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=45) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                try:
                    payload = json.loads(e.read())
                except ValueError:
                    payload = {}
                if e.code == 429 and attempt < 5:      # test mode throttles quick calls
                    sleep(delay)
                    delay *= 2
                    continue
                return e.code, payload
            except urllib.error.URLError as e:
                raise ChaseError(f"cannot reach Razorpay: {e.reason}")
        return 429, {}
    return call


def minor(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value())


def reference(invoice: str, amount: Decimal, attempt: int = 1) -> str:
    """Unique per invoice, open amount and attempt, within Razorpay's 40 characters.

    The amount and the attempt suffix are never cut off: a long invoice number is
    shortened and given a hash of itself instead, so two invoices never share a reference.
    """
    tail = f"-{minor(amount)}" + (f"-{attempt}" if attempt > 1 else "")
    head = invoice
    if len(head) + len(tail) > 40:
        digest = hashlib.sha1(invoice.encode()).hexdigest()[:8]
        head = f"{invoice[:40 - len(tail) - 9]}~{digest}"
    return head + tail


# --- the record ----------------------------------------------------------------

def _path(root: Path) -> Path:
    return Path(root) / "razorpay" / "links.json"


def _read(root: Path) -> dict:
    p = _path(root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _link(d: dict) -> PayLink:
    return PayLink(d["invoice"], d["link_id"], d["url"], d["currency"], Decimal(d["amount"]),
                   d["status"], d["reference"], d["created"], d.get("simulated", False))


def load(root: Path) -> dict[str, PayLink]:
    """The current link per invoice."""
    return {d["invoice"]: _link(d) for d in _read(root).get("links", [])}


def superseded(root: Path) -> list[PayLink]:
    """Earlier links, each cancelled before its replacement was created."""
    return [_link(d) for d in _read(root).get("superseded", [])]


def _dump(l: PayLink) -> dict:
    return {**l.__dict__, "amount": str(l.amount)}


def save(root: Path, links: dict[str, PayLink], retired: Optional[list[PayLink]] = None) -> None:
    old = _read(root).get("superseded", [])
    write_atomic(_path(root), json.dumps({"links": [_dump(l) for l in links.values()],
                                          "superseded": old + [_dump(l) for l in retired or []]}, indent=1))


def _from_api(invoice: str, d: dict, simulated: bool = False) -> PayLink:
    cur = d.get("currency", "INR")
    return PayLink(invoice, d.get("id", ""), d.get("short_url", ""), cur, Decimal(int(d.get("amount", 0))) / 100,
                   d.get("status", "created"), d.get("reference_id", ""),
                   datetime.fromtimestamp(int(d.get("created_at") or time.time()), tz=timezone.utc)
                   .isoformat(timespec="seconds"), simulated)


# --- create, refresh, cancel ---------------------------------------------------------

def payload(inv: Invoice, amount: Decimal, ref: str = "") -> dict:
    return {
        "amount": minor(amount), "currency": inv.currency, "accept_partial": False,
        "reference_id": ref or reference(inv.number, amount),
        "description": f"Invoice {inv.number}"[:2048],
        "customer": {"name": inv.client[:100]},
        "notify": {"sms": False, "email": False},       # Closebook never contacts the client
        "reminder_enable": False,
        "notes": {"invoice_number": inv.number, "client": inv.client[:200], "created_by": "closebook"},
    }


def _cancel_at_razorpay(l: PayLink, call: Optional[Caller]) -> None:
    if l.simulated or not l.open:
        return
    if call is None:
        raise ChaseError(f"{l.link_id} is a real Razorpay link: Razorpay keys are needed to cancel it")
    status, body = call("POST", f"/v1/payment_links/{l.link_id}/cancel", {})
    if status != 200:
        desc = ((body or {}).get("error") or {}).get("description", "")
        raise ChaseError(f"Razorpay would not cancel {l.link_id}: HTTP {status} {desc}".strip())


def create(root: Path, inv: Invoice, amount: Decimal, call: Optional[Caller], key_id: str = "",
           allow_live: bool = False) -> tuple[PayLink, bool]:
    """Create (or reuse) the link for this invoice's open amount. Returns (link, new): new is False
    when an open link for this amount already existed, here or at Razorpay.

    If the invoice already has an open link for a different amount (a part payment arrived
    since), that link is cancelled at Razorpay first, so a client never holds two. Network calls
    happen outside the file lock; Razorpay's unique reference keeps two racing clicks to one link."""
    if amount <= 0:
        raise ChaseError(f"{inv.number} has nothing open")
    if call is not None and key_id.startswith("rzp_live_") and not allow_live:
        raise ChaseError('live keys: set "allow_live_links": true in data/config.json to create real links')
    have = load(root).get(inv.number)
    if have and have.open and have.amount == amount:
        return have, False
    retired = []
    if have and have.open:
        _cancel_at_razorpay(have, call)
        retired.append(PayLink(**{**have.__dict__, "status": "cancelled"}))
    new = True
    if call is None:                                   # the demo: no keys, no network
        n = len(load(root)) + len(superseded(root)) + 1
        link = PayLink(inv.number, f"plink_demo{n:04d}", f"https://pay.example/{inv.number}",
                       inv.currency, amount, "created", reference(inv.number, amount),
                       datetime.now(timezone.utc).isoformat(timespec="seconds"), True)
    else:
        link, new = _create_at_razorpay(inv, amount, call)
    with folder_lock(_path(root).parent):
        links = load(root)
        links[inv.number] = link
        save(root, links, retired)
    return link, new


def _create_at_razorpay(inv: Invoice, amount: Decimal, call: Caller) -> tuple[PayLink, bool]:
    for attempt in range(1, 4):
        # a cancelled or expired link keeps its reference for ever, so a new one gets "-2", "-3"
        r = reference(inv.number, amount, attempt)
        status, body = call("POST", "/v1/payment_links", payload(inv, amount, r))
        if status == 200:
            return _from_api(inv.number, body), True
        desc = ((body or {}).get("error") or {}).get("description", "")
        if status == 401:
            raise ChaseError("Razorpay rejected the keys (401)")
        if status != 400:
            raise ChaseError(f"Razorpay refused the link: HTTP {status} {desc}".strip())
        # Usually the reference was used before (another device, a lost record). Razorpay's wording
        # for that is not documented, so look the reference up rather than parse the message.
        s2, body2 = call("GET", f"/v1/payment_links?reference_id={r}", None)
        found = [l for l in (body2 or {}).get("payment_links", []) if l.get("reference_id") == r] \
            if s2 == 200 else []
        if not found:
            raise ChaseError(f"Razorpay refused the link: HTTP {status} {desc}".strip())
        f = found[0]
        if f.get("status") in OPEN_STATES and int(f.get("amount", -1)) == minor(amount) \
                and f.get("currency") == inv.currency:
            return _from_api(inv.number, f), False
    raise ChaseError(f"{inv.number}: earlier links for this amount are closed at Razorpay "
                     f"({reference(inv.number, amount)} to -3); create one in the Razorpay dashboard")


def refresh(root: Path, call: Caller) -> int:
    """Update each open link's status from Razorpay. Returns how many changed."""
    fetched = {}
    for n, l in load(root).items():
        if l.simulated or not l.open:
            continue
        status, body = call("GET", f"/v1/payment_links/{l.link_id}", None)
        if status == 200 and body.get("status"):
            fetched[l.link_id] = body["status"]
    changed = 0
    with folder_lock(_path(root).parent):
        links = load(root)
        for n, l in list(links.items()):
            st = fetched.get(l.link_id)
            if st and st != l.status:
                links[n] = PayLink(**{**l.__dict__, "status": st})
                changed += 1
        save(root, links)
    return changed


def cancel(root: Path, invoice: str, call: Optional[Caller]) -> PayLink:
    l = load(root).get(invoice)
    if not l:
        raise ChaseError(f"no payment link for {invoice}")
    if not l.open:
        raise ChaseError(f"the link for {invoice} is already {l.status}; nothing to cancel")
    _cancel_at_razorpay(l, call)
    with folder_lock(_path(root).parent):
        links = load(root)
        cur = links.get(invoice)
        if cur and cur.link_id == l.link_id:
            links[invoice] = PayLink(**{**cur.__dict__, "status": "cancelled"})
            save(root, links)
    return PayLink(**{**l.__dict__, "status": "cancelled"})


def current(books: Books, res: CloseResult) -> dict[str, str]:
    """invoice -> URL, only for open links whose amount is exactly what is open now."""
    from .analytics import open_amounts
    opened = open_amounts(books, res)
    return {n: url for n, (url, amt) in books.pay_links.items() if opened.get(n) == amt}


def to_cancel(links: dict[str, PayLink], books: Books, res: CloseResult) -> list[PayLink]:
    """Open links whose invoice no longer has that amount open: a client could pay twice."""
    from .analytics import open_amounts
    opened = open_amounts(books, res)
    return [l for l in links.values() if l.open and opened.get(l.invoice) != l.amount]


def caller_from_env(env_root: Path) -> tuple[Caller, str]:
    from .sync import keys_from_env
    try:
        kid, sec = keys_from_env(env_root)
    except SyncError as e:
        raise ChaseError(str(e))
    return http_caller(kid, sec), kid
