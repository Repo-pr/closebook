from datetime import date
from decimal import Decimal

import pytest

from closebook.models import (BankCredit, Books, Code, Fira, Invoice, Lut,
                              Method, Payment)
from closebook.reconcile import close, norm
from closebook.scorecard import run
from closebook.synth import generate

D = Decimal
LUT = [Lut("ARN1", date(2026, 1, 1), date(2026, 12, 31))]


def inv(no, d, client="Acme Inc", amt="1000", cur="USD"):
    return Invoice(no, d, client, "US", cur, D(amt))


def pay(pid, d, amt, ref=None, payer="ACME INC.", cur="USD", sid="setl_1", utr="U1"):
    inr = D(amt) * 84
    return Payment(pid, d, payer, cur, D(amt), inr, D("0"), D("0"), sid, utr, ref)


def books(invoices, payments, firas=None, bank=None, luts=LUT):
    if firas is None:
        firas = [Fira("F" + p.payment_id, p.payment_id, p.currency, p.amount, p.amount_inr) for p in payments]
    if bank is None:
        nets = {}
        for p in payments:
            nets.setdefault(p.utr, D("0"))
            nets[p.utr] += p.amount_inr - p.fee - p.tax - (p.amount_inr * p.refunded / p.amount if p.amount else 0)
        bank = [BankCredit(date(2026, 12, 1), u, a) for u, a in nets.items()]
    return Books(invoices, payments, firas, bank, luts, date(2026, 11, 30))


def codes(res):
    return {(e.code, e.subject) for e in res.exceptions}


def test_norm_handles_suffixes_and_dots():
    assert norm("LUMEN STUDIO B.V.") == norm("Lumen Studio BV") == "lumen studio"
    assert norm("Harbour & Co Pty Ltd") == norm("HARBOUR AND CO PTY LTD")


def test_reference_match_closes_invoice():
    b = books([inv("I1", date(2026, 5, 1))], [pay("p1", date(2026, 5, 10), "1000", ref="I1")])
    r = close(b)
    assert r.closed == ["I1"] and r.links[0].method == Method.REF_EXACT


def test_two_equal_invoices_no_reference_abstains():
    b = books([inv("I1", date(2026, 5, 1)), inv("I2", date(2026, 6, 1))],
              [pay("p1", date(2026, 6, 10), "1000")])
    r = close(b)
    assert r.links == []
    assert (Code.AMBIGUOUS_MATCH, "p1") in codes(r)
    assert {(Code.NEEDS_REVIEW, "I1"), (Code.NEEDS_REVIEW, "I2")} <= codes(r)
    assert r.closed == []


def test_single_vs_combination_abstains():
    # 3000 is one invoice, and also 1000 + 2000
    b = books([inv("A", date(2026, 5, 1), amt="1000"), inv("B", date(2026, 5, 2), amt="2000"),
               inv("C", date(2026, 5, 3), amt="3000")], [pay("p1", date(2026, 5, 20), "3000")])
    r = close(b)
    assert r.links == [] and (Code.AMBIGUOUS_MATCH, "p1") in codes(r)


def test_unique_combination_links_all():
    b = books([inv("A", date(2026, 5, 1), amt="1100"), inv("B", date(2026, 5, 2), amt="2300")],
              [pay("p1", date(2026, 5, 20), "3400")])
    r = close(b)
    assert {l.invoice_number for l in r.links} == {"A", "B"}
    assert all(l.method == Method.CLIENT_COMBINATION for l in r.links)


def test_duplicate_payment_flagged_not_linked():
    b = books([inv("I1", date(2026, 5, 1))],
              [pay("p1", date(2026, 5, 10), "1000", ref="I1"), pay("p2", date(2026, 5, 11), "1000", ref="I1")])
    r = close(b)
    assert (Code.DUPLICATE_PAYMENT, "p2") in codes(r) and len(r.links) == 1


def test_missing_fira_and_bank_block_close():
    p = pay("p1", date(2026, 5, 10), "1000", ref="I1")
    r = close(books([inv("I1", date(2026, 5, 1))], [p], firas=[], bank=[]))
    assert {(Code.FIRA_MISSING, "I1"), (Code.NOT_IN_BANK, "I1")} <= codes(r)
    assert r.closed == []


def test_lut_gap_flagged():
    r = close(books([inv("I1", date(2026, 5, 1))], [pay("p1", date(2026, 5, 10), "1000", ref="I1")], luts=[]))
    assert (Code.LUT_NOT_IN_FORCE, "I1") in codes(r)


def test_generator_is_deterministic():
    a, b = generate(120, 9), generate(120, 9)
    assert a.books.payments == b.books.payments and a.truth.links == b.truth.links


@pytest.mark.parametrize("n,seeds", [(120, [1, 2, 3, 4, 5]), (500, [101, 202])])
def test_scorecard_gates(n, seeds):
    rep = run(n, seeds)
    assert rep["wrong_links"] == 0          # never guess money onto the wrong invoice
    assert rep["false_closes"] == 0         # never close an invoice with a problem
    assert rep["exception_recall"]["min"] == 1.0
    assert rep["link_recall"]["min"] >= 0.75


# FEMA clock: dates hand-checked against the table read 5 Nov 2026.
from closebook.rules import realisation_due  # noqa: E402


@pytest.mark.parametrize("issued,due,months,unsettled", [
    (date(2025, 6, 10), date(2026, 3, 10), 9, False),    # 2015 regs, nine months
    (date(2026, 1, 15), date(2027, 4, 15), 15, False),   # inside the 15-month window
    (date(2026, 7, 31), date(2027, 4, 30), 9, False),    # back to nine; 31 Apr does not exist
    (date(2026, 10, 1), date(2027, 7, 1), 9, False),     # 2026 regs, from invoice date
    (date(2025, 11, 20), date(2027, 2, 20), 15, True),   # 7 days after an assumed commencement
])
def test_fema_clock(issued, due, months, unsettled):
    d = realisation_due(issued)
    assert (d.due, d.months, d.unsettled) == (due, months, unsettled)


def test_inr_invoice_under_2026_regs_gets_twelve_months():
    assert realisation_due(date(2026, 10, 5), "INR").months == 12


def test_pack_writes_all_files_and_never_guesses_a_rate(tmp_path):
    from closebook.pack import build
    import csv as _csv
    b = generate(120, 7).books
    build(b, tmp_path)
    for f in ("summary.md", "closed.csv", "exceptions.csv", "fees_fx.csv", "gstr1_exports.csv"):
        assert (tmp_path / f).exists()
    rows = list(_csv.DictReader((tmp_path / "gstr1_exports.csv").open()))
    assert rows and all(r["Port Code"] == "" for r in rows)          # services
    unpaid = [r for r in rows if "unpaid" in r["closebook_note"]]
    assert unpaid and all(r["Taxable Value"] == "" for r in unpaid)  # no invented rate
    fees = list(_csv.DictReader((tmp_path / "fees_fx.csv").open()))
    assert all(Decimal(r["fee_total"]) == Decimal(r["fee_ex_gst"]) + Decimal(r["gst_on_fee"]) for r in fees)
