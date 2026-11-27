"""Create a small batch of TEST-mode payment links, one per invoice. Run locally:

    python scripts/razorpay_seed.py

Refuses live keys. Each link carries the invoice number in reference_id and
notes.invoice_number, the way an exporter would tag it, so Closebook can
match on it. Every response (including refusals) is saved to
evidence/razorpay/seed/. Re-running is safe: Razorpay rejects a repeated
reference_id, and that refusal is recorded rather than retried.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from razorpay_probe import API, ROOT, load_env  # noqa: E402

import base64  # noqa: E402
import time  # noqa: E402

OUT = ROOT / "evidence" / "razorpay" / "seed"

# (invoice number, currency, amount in major units, client)
INVOICES = [
    ("CBT-2611-0001", "USD", "1200.00", "Acme Inc"),
    ("CBT-2611-0002", "EUR", "850.00", "Nordwind GmbH"),
    ("CBT-2611-0003", "GBP", "640.00", "Kestrel Labs Ltd"),
    ("CBT-2611-0004", "USD", "300.00", "Pixelforge Corp"),
    ("CBT-2611-0005", "INR", "25000.00", "Domestic control"),   # control: should always work
    ("CBT-2611-0006", "USD", "450.00", "Brightline LLC"),
]


def minor(amount: str) -> int:
    whole, _, frac = amount.partition(".")
    return int(whole) * 100 + int((frac + "00")[:2])


def post(auth: str, payload: dict, tries: int = 5) -> tuple[int, dict]:
    """POST with backoff on 429 (test mode throttles quick back-to-back calls)."""
    delay = 2.0
    for attempt in range(tries):
        req = urllib.request.Request(API + "/v1/payment_links", data=json.dumps(payload).encode(),
                                     method="POST", headers={"Authorization": "Basic " + auth,
                                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
            except ValueError:
                body = {"error": "non-JSON response"}
            if e.code != 429 or attempt == tries - 1:
                return e.code, body
            print(f"  429, waiting {delay:.0f}s before retry {attempt + 2}/{tries}")
            time.sleep(delay)
            delay *= 2
    return 429, {}


def main() -> None:
    env = load_env()
    key, secret = env.get("RAZORPAY_KEY_ID", ""), env.get("RAZORPAY_KEY_SECRET", "")
    if not key.startswith("rzp_test_"):
        sys.exit("Refusing to run: not a test key.")
    auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    # What already exists in Razorpay is the truth, not a local file.
    req = urllib.request.Request(API + "/v1/payment_links?count=100", headers={"Authorization": "Basic " + auth})
    with urllib.request.urlopen(req, timeout=30) as r:
        existing = {pl.get("reference_id"): pl for pl in json.load(r).get("payment_links", [])}
    done = set(existing)
    rows = [{"invoice": ref, "currency": pl.get("currency"), "amount": str(pl.get("amount", 0) / 100),
             "status": 200, "link": pl.get("short_url"), "link_status": pl.get("status"), "error": None}
            for ref, pl in existing.items() if ref]
    for number, cur, amount, client in INVOICES:
        if number in done:
            print(f"{number}  already created, skipping")
            continue
        payload = {
            "amount": minor(amount), "currency": cur, "reference_id": number,
            "description": f"Invoice {number} for {client}",
            "customer": {"name": client},
            "notify": {"sms": False, "email": False},
            "notes": {"invoice_number": number, "client": client},
        }
        status, body = post(auth, payload)
        (OUT / f"{number}.json").write_text(json.dumps({"request": payload, "status": status,
                                                         "body": body}, indent=2))
        url = body.get("short_url") if status == 200 else None
        err = (body.get("error") or {}).get("description") if status != 200 else None
        rows.append({"invoice": number, "currency": cur, "amount": amount, "status": status,
                     "link": url, "error": err})
        print(f"{number}  {cur} {amount:>9}  HTTP {status}  {url or err}")
        time.sleep(1.5)
    (OUT / "links.json").write_text(json.dumps(rows, indent=2))
    print(f"\nSaved to {OUT}")


if __name__ == "__main__":
    main()
