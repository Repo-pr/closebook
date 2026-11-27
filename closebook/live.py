"""Close the real test-mode books.

    python scripts/razorpay_probe.py          # refresh evidence (on your machine)
    python -m closebook.live                  # close against it
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from .ingest import books_from_evidence
from .models import Lut
from .reconcile import close

ROOT = Path(__file__).resolve().parent.parent
# Illustrative LUT for the demo account; replace with your own ARN and dates.
DEMO_LUT = [Lut("DEMO-LUT", date(2026, 4, 1), date(2027, 3, 31))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence", default=str(ROOT / "evidence" / "razorpay"))
    ap.add_argument("--invoices", default=str(ROOT / "examples" / "invoices_test_mode.csv"))
    a = ap.parse_args()
    books = books_from_evidence(Path(a.evidence), Path(a.invoices), luts=DEMO_LUT)
    res = close(books)
    print(f"{len(books.invoices)} invoices, {len(books.payments)} captured payments, "
          f"{len(books.attempts)} refused attempts\n")
    for l in res.links:
        print(f"LINK   {l.payment_id} -> {l.invoice_number}  {l.method.value}  {l.amount}")
    print()
    for e in sorted(res.exceptions, key=lambda e: (e.subject, e.code.value)):
        print(f"{e.code.value:20} {e.subject:16} {e.detail}")
    print(f"\nClosed: {', '.join(res.closed) or 'none'}")
    print(f"Razorpay fees incl. GST: INR {res.fee_inr}  (of which GST INR {res.tax_inr})")


if __name__ == "__main__":
    main()
