"""Against real Razorpay test-mode output (redacted), saved 24 Nov 2026."""
from decimal import Decimal
from pathlib import Path

from closebook.ingest import books_from_evidence, payments_from_api
from closebook.models import Code
from closebook.reconcile import close

FIX = Path(__file__).parent / "fixtures"
CSV = Path(__file__).parent.parent / "examples" / "invoices_test_mode.csv"


def test_fee_includes_gst_and_is_not_double_counted():
    pays, _ = payments_from_api(FIX / "payments.json")
    (p,) = pays
    assert (p.amount, p.fee, p.tax) == (Decimal("25000.00"), Decimal("649.00"), Decimal("99.00"))
    assert p.fee - p.tax == Decimal("550.00")          # 2.2% before GST
    assert p.tax == (p.fee - p.tax) * Decimal("0.18")


def test_refused_international_attempts_kept_with_fx():
    _, attempts = payments_from_api(FIX / "payments.json")
    assert len(attempts) == 2
    a = attempts[0]
    assert a.error_reason == "international_transaction_not_allowed"
    assert a.invoice_ref == "CBT-2611-0001"
    assert a.base_amount_inr == Decimal("109201.95")   # Razorpay's USD->INR at the time


def test_live_close():
    r = close(books_from_evidence(FIX, CSV))
    got = {(e.code, e.subject) for e in r.exceptions}
    assert [(l.payment_id, l.invoice_number) for l in r.links] == [("pay_U3y3020PEQ33lF", "CBT-2611-0005")]
    assert (Code.PAYMENT_BLOCKED, "CBT-2611-0001") in got
    assert (Code.AWAITING_SETTLEMENT, "CBT-2611-0005") in got
    # domestic invoice: no FIRA or LUT demanded
    assert not any(s == "CBT-2611-0005" and c in (Code.FIRA_MISSING, Code.LUT_NOT_IN_FORCE) for c, s in got)
    assert r.closed == []


def test_no_personal_data_in_fixture():
    text = (FIX / "payments.json").read_text()
    assert "@gmail.com" not in text and "+91" not in text
