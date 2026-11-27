"""Read-only probe of Razorpay test mode. Run on your own machine:

    python scripts/razorpay_probe.py

Reads RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET from .env, refuses live keys,
calls only GET endpoints, and saves each raw response to evidence/razorpay/
so the claims in the README are backed by real test-mode output.
The secret is never printed or written anywhere.
"""

from __future__ import annotations

import base64
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "evidence" / "razorpay"
API = "https://api.razorpay.com"
NOW = datetime.now(timezone.utc)

PROBES = [
    ("payments", "/v1/payments?count=10"),
    ("settlements", "/v1/settlements?count=10"),
    ("recon_this_month", f"/v1/settlements/recon/combined?year={NOW.year}&month={NOW.month}&count=10"),
    ("orders", "/v1/orders?count=10"),
    ("invoices", "/v1/invoices?count=10"),
    ("payment_links", "/v1/payment_links?count=10"),
]


def load_env() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        sys.exit("No .env in the project folder.")
    kv = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip().strip('"').strip("'")
    return kv


PII_KEYS = {"email", "contact", "vpa", "name"}


def redact(obj):
    """Drop personal details before anything is written (evidence goes to GitHub)."""
    if isinstance(obj, dict):
        return {k: ("[redacted]" if k in PII_KEYS and v else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    return obj


def main() -> None:
    env = load_env()
    key, secret = env.get("RAZORPAY_KEY_ID", ""), env.get("RAZORPAY_KEY_SECRET", "")
    if not key.startswith("rzp_test_"):
        sys.exit("Refusing to run: RAZORPAY_KEY_ID is not a test key (rzp_test_...).")
    if not secret:
        sys.exit("RAZORPAY_KEY_SECRET is empty.")
    auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {"probed_at": NOW.isoformat(), "key_id_prefix": key[:9], "results": {}}

    for name, path in PROBES:
        req = urllib.request.Request(API + path, headers={"Authorization": "Basic " + auth})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body, status = json.load(r), r.status
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                body = json.loads(e.read())
            except ValueError:
                body = {"error": "non-JSON response"}
        except urllib.error.URLError as e:
            status, body = None, {"error": str(e.reason)}
        body = redact(body)
        (OUT / f"{name}.json").write_text(json.dumps({"request": "GET " + path, "status": status,
                                                       "body": body}, indent=2))
        count = body.get("count") if isinstance(body, dict) else None
        summary["results"][name] = {"status": status, "count": count}
        print(f"{name:18} HTTP {status}  count={count}")

    (OUT / "summary.json").write_text(json.dumps(summary, indent=2))
    print(f"\nSaved raw responses to {OUT}")


if __name__ == "__main__":
    main()
