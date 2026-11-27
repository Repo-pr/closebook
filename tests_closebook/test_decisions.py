"""A person's decisions feed the next close; refunds and real settlements are honoured."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from closebook.models import BankCredit, Code, Decision, Method, Settlement
from closebook.reconcile import close
from test_close import books, codes, inv, pay

D = Decimal


def test_person_resolves_an_ambiguous_payment():
    b = books([inv("I1", date(2026, 5, 1)), inv("I2", date(2026, 6, 1))], [pay("p1", date(2026, 6, 10), "1000")])
    assert (Code.AMBIGUOUS_MATCH, "p1") in codes(close(b))
    b.decisions = [Decision("link", payment_id="p1", invoices=("I2",), by="priyanshu")]
    r = close(b)
    assert [(l.invoice_number, l.method) for l in r.links] == [("I2", Method.MANUAL)]
    assert "I2" in r.closed and (Code.UNPAID, "I1") in codes(r)


def test_manual_link_across_invoices_splits_in_order():
    b = books([inv("A", date(2026, 5, 1), amt="1000"), inv("B", date(2026, 5, 2), amt="500")],
              [pay("p1", date(2026, 5, 20), "1500", payer="SOMEONE ELSE")])
    b.decisions = [Decision("link", payment_id="p1", invoices=("A", "B"))]
    r = close(b)
    assert {(l.invoice_number, l.amount) for l in r.links} == {("A", D("1000")), ("B", D("500"))}
    assert set(r.closed) == {"A", "B"}


def test_not_revenue_leaves_the_queue():
    b = books([], [pay("p1", date(2026, 5, 20), "77", payer="Owner transfer")])
    assert (Code.UNMATCHED_PAYMENT, "p1") in codes(close(b))
    b.decisions = [Decision("not_revenue", payment_id="p1")]
    r = close(b)
    assert r.exceptions == [] and r.excluded == ["p1"]


def test_sign_off_closes_an_invoice_and_is_kept():
    b = books([inv("I1", date(2026, 5, 1))], [pay("p1", date(2026, 5, 10), "1000", ref="I1")], luts=[])
    b.decisions = [Decision("accept", code="LUT_NOT_IN_FORCE", subject="I1", note="CA: IGST paid")]
    r = close(b)
    assert "I1" in r.closed and [e.code for e in r.accepted] == [Code.LUT_NOT_IN_FORCE]


def test_refunded_duplicate_stops_being_a_duplicate():
    p1, p2 = pay("p1", date(2026, 5, 10), "1000", ref="I1"), pay("p2", date(2026, 5, 11), "1000", ref="I1")
    b = books([inv("I1", date(2026, 5, 1))], [p1, p2])
    assert (Code.DUPLICATE_PAYMENT, "p2") in codes(close(b))
    b = books([inv("I1", date(2026, 5, 1))], [p1, replace(p2, refunded=D("1000"))])   # Razorpay pays out less
    r = close(b)
    assert r.exceptions == [] and r.excluded == ["p2"] and r.closed == ["I1"]


def test_partial_refund_reopens_the_invoice():
    b = books([inv("I1", date(2026, 5, 1))],
              [replace(pay("p1", date(2026, 5, 10), "1000", ref="I1"), refunded=D("200"))])
    r = close(b)
    assert (Code.PARTIAL_PAYMENT, "I1") in codes(r)


def test_real_settlement_amount_is_what_the_bank_must_show():
    p = pay("p1", date(2026, 5, 10), "1000", ref="I1", sid="setl_A", utr="UTR9")
    s = Settlement("setl_A", D("83500.00"), "UTR9", date(2026, 5, 12))
    ok = books([inv("I1", date(2026, 5, 1))], [p], bank=[BankCredit(date(2026, 5, 13), "UTR9", D("83500.00"))])
    ok.settlements = {"setl_A": s}
    assert close(ok).closed == ["I1"]
    bad = books([inv("I1", date(2026, 5, 1))], [p], bank=[BankCredit(date(2026, 5, 13), "UTR9", D("84000.00"))])
    bad.settlements = {"setl_A": s}
    assert (Code.NOT_IN_BANK, "I1") in codes(close(bad))


def test_bank_line_without_utr_matched_by_amount_date_and_narration():
    p = pay("p1", date(2026, 5, 10), "1000", ref="I1", sid="setl_A", utr="")
    s = Settlement("setl_A", D("83500.00"), "", date(2026, 5, 12))
    line = BankCredit(date(2026, 5, 14), "", D("83500.00"), "NEFT CR RAZORPAY SOFTWARE PVT LTD")
    b = books([inv("I1", date(2026, 5, 1))], [p], bank=[line])
    b.settlements = {"setl_A": s}
    assert close(b).closed == ["I1"]
    # the same amount from someone else is not proof
    b.bank = [replace(line, narration="NEFT CR JOHN DOE")]
    assert (Code.NOT_IN_BANK, "I1") in codes(close(b))


def test_utr_found_inside_narration():
    p = pay("p1", date(2026, 5, 10), "1000", ref="I1", sid="setl_A", utr="AXISN12345678")
    s = Settlement("setl_A", D("83500.00"), "AXISN12345678", date(2026, 5, 12))
    line = BankCredit(date(2026, 5, 13), "", D("83500.00"), "NEFT CR-AXISN12345678-RAZORPAY")
    b = books([inv("I1", date(2026, 5, 1))], [p], bank=[line])
    b.settlements = {"setl_A": s}
    assert close(b).closed == ["I1"]


def test_partial_payment_past_realisation_is_overdue_on_the_balance():
    b = books([inv("I1", date(2025, 3, 1))], [pay("p1", date(2025, 4, 1), "600", ref="I1")])
    got = codes(close(b))
    assert (Code.PARTIAL_PAYMENT, "I1") in got and (Code.REALISATION_OVERDUE, "I1") in got
