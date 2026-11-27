"""FX, the Razorpay audit, the GST refund, the month close, collections, AD-bank letters and the new
matching cases: each checked against numbers worked out independently, not just run."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from closebook.models import BankCredit, Books, Code, Decision, Fira, Invoice, Lut, Method, Payment
from closebook.rates import RefRates
from closebook.reconcile import close
from closebook.store import ImportError_, Store, import_rates, write_sample
from closebook.synth import CONTRACT, generate

D = Decimal
LUT = [Lut("ARN", date(2026, 1, 1), date(2026, 12, 31))]


def rates(**by_cur):
    r = RefRates(source="test")
    for cur, rows in by_cur.items():
        for d, v in rows:
            r.add(cur, d, D(v))
    return r.finish()


def one_invoice_paid(applied="84.00", booked="85.00", on_pay="83.50", fee="0"):
    inv = Invoice("E1", date(2026, 3, 2), "Acme Inc", "US", "USD", D("1000"))
    p = Payment("p1", date(2026, 4, 1), "ACME INC", "USD", D("1000"), D("1000") * D(applied), D(fee), D("0"),
                "s1", "U1", "E1")
    b = Books([inv], [p], [Fira("F1", "p1", "USD", D("1000"), p.amount_inr)],
              [BankCredit(date(2026, 4, 3), "U1", p.amount_inr - D(fee))], LUT, date(2026, 4, 30),
              ref_rates=rates(USD=[(date(2026, 3, 2), booked), (date(2026, 4, 1), on_pay), (date(2026, 4, 30), "86")]))
    return b, close(b)


# --- reference rates and FX --------------------------------------------------------

def test_rates_look_back_over_weekends_but_not_beyond_a_week():
    r = rates(USD=[(date(2026, 3, 6), "85")])                      # a Friday
    assert r.rate("USD", date(2026, 3, 8)) == D("85")               # Sunday: Friday's rate
    assert r.rate("USD", date(2026, 3, 14)) is None                 # eight days on: no rate, no guess
    assert r.rate("INR", date(2026, 3, 8)) == 1 and r.rate("EUR", date(2026, 3, 8)) is None
    rows = import_rates("Date,Currency,Rate\n06-03-2026,USD,85.1234\n")
    assert rows == [(date(2026, 3, 6), "USD", D("85.1234"))]
    with pytest.raises(ImportError_):
        import_rates("Date,Currency,Rate\n06-03-2026,USD,-1\n")


def test_fx_gain_splits_exactly_into_market_and_markup():
    from closebook.fx import report
    b, r = one_invoice_paid()
    x = report(b, r).realised[0]
    assert x.booked_inr == D("85000.00") and x.realised_inr == D("84000.00")
    assert x.market == D("-1500.00")             # 83.50 on the day against 85.00 booked
    assert x.markup == D("500.00")               # Razorpay gave 84.00 against 83.50: better than reference
    assert x.gain == x.market + x.markup == D("-1000.00")


def test_open_invoices_valued_at_todays_rate():
    from closebook.fx import report
    inv = Invoice("E2", date(2026, 3, 2), "Acme Inc", "US", "USD", D("500"))
    b = Books([inv], [], [], [], LUT, date(2026, 4, 30),
              ref_rates=rates(USD=[(date(2026, 3, 2), "85"), (date(2026, 4, 30), "86")]))
    o = report(b, close(b)).open[0]
    assert o.inr_today == D("43000.00") and o.unrealised == D("500.00")


def test_tally_fx_journal_balances_and_clears_the_client():
    from closebook.tally import vouchers
    b, r = one_invoice_paid()
    vs = vouchers(b, r, {"post_fx": True})
    fx = [v for v in vs if v.number.startswith("CB/FX/")]
    assert len(fx) == 1 and fx[0].balanced
    client = sum(e.amount for v in vs for e in v.entries if e.ledger == "Acme Inc")
    assert client == D("-84000.00") + D("-1000.00")    # receipt at realised, plus the loss: 85,000 booked
    assert not [v for v in vouchers(b, r) if v.number.startswith("CB/FX/")]   # off unless asked


# --- Razorpay audit -----------------------------------------------------------------

def test_audit_finds_exactly_the_planted_overcharges_and_late_settlements():
    from closebook.audit import run
    g = generate(120, 7)
    r = close(g.books)
    a = run(g.books, r, CONTRACT)
    over = {f.payment_id for f in a.findings if f.kind == "overcharge"}
    planted = {p.payment_id for p in g.books.payments if p.amount_inr and (p.fee - p.tax) / p.amount_inr > D("0.031")}
    assert over == planted and over
    for f in a.findings:
        if f.kind == "overcharge":
            p = next(x for x in g.books.payments if x.payment_id == f.payment_id)
            assert abs(f.inr - p.amount_inr * D("0.005") * D("1.18")) < D("0.05")   # 0.5 pp extra, with GST
    late = {f.payment_id for f in a.findings if f.kind == "late_settlement"}
    for pid in late:
        p = next(x for x in g.books.payments if x.payment_id == pid)
        assert (r.banked[p.settlement_id].credit_date - p.created).days > 7
    assert a.fx_markup_pct is not None and D("0.3") <= a.fx_markup_pct <= D("1.8")


def test_audit_without_a_contract_flags_outliers_not_everything():
    from closebook.audit import run
    g = generate(120, 7)
    a = run(g.books, close(g.books))
    assert 0 < sum(1 for f in a.findings if f.kind == "above_usual") <= 5
    assert not [f for f in a.findings if f.kind == "overcharge"]


def test_gst_on_fee_mismatch_is_found():
    from closebook.audit import run
    b, r = one_invoice_paid(fee="2000")
    b.payments = [replace(b.payments[0], fee=D("2000"), tax=D("100"))]   # 18% of 1,900 is 342
    assert [f.kind for f in run(b, close(b)).findings if f.kind == "gst"] == ["gst"]


# --- GST refund ---------------------------------------------------------------------

def test_refund_formula_and_eligibility():
    from closebook.refund import build, quarter
    b, r = one_invoice_paid()
    rf = build(b, r, date(2026, 4, 1), date(2026, 6, 30),
               {"refund": {"net_itc_inr": "50000", "adjusted_total_turnover_inr": "1000000"}})
    assert [x.invoice for x in rf.rows] == ["E1"] and rf.turnover == D("84000.00")
    assert rf.amount == D("4200.00")                                     # 84,000 × 50,000 ÷ 10,00,000
    assert rf.rows[0].file_by == date(2028, 4, 1)
    assert build(b, r, date(2026, 1, 1), date(2026, 3, 31)).rows == []   # paid outside the period
    b2 = replace(b, firas=[])
    rf2 = build(b2, close(b2), date(2026, 4, 1), date(2026, 6, 30))
    assert rf2.rows == [] and rf2.held == [("E1", "no e-FIRA for the payment")] and rf2.amount is None
    assert quarter(date(2026, 11, 30)) == (date(2026, 10, 1), date(2026, 12, 31))
    big = build(b, r, date(2026, 4, 1), date(2026, 6, 30),
                {"refund": {"net_itc_inr": "50000", "adjusted_total_turnover_inr": "1000"}})
    assert big.amount == D("50000")                                       # never more than the Net ITC


# --- the month close ----------------------------------------------------------------

def test_month_view_checklist_and_lock(tmp_path):
    from closebook.period import checklist, months, touches_locked, view
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    assert months(b)[-1] == "2026-11"
    v = view(b, r, "2026-10")
    assert v.issued == sum(1 for i in b.invoices if i.issue_date.strftime("%Y-%m") == "2026-10")
    checks = {c.key: c for c in checklist(b, r, "2026-11", tmp_path, tuple(s.active_decisions()))}
    assert checks["razorpay"].ok and not checks["signoff"].ok and not checks["pack"].ok
    s.record(Decision("signoff", subject="2026-11", note="CA Rao"))
    lock = s.record(Decision("lock", subject="2026-06"))
    june_pay = next(p for p in b.payments if p.created.strftime("%Y-%m") == "2026-06")
    assert touches_locked(b, s.active_decisions(), june_pay.payment_id) == "2026-06"
    s.record(Decision("undo", subject="2026-06", target=lock.id))
    assert touches_locked(b, s.active_decisions(), june_pay.payment_id) == ""
    checks = {c.key: c for c in checklist(b, r, "2026-11", tmp_path, tuple(s.active_decisions()))}
    assert checks["signoff"].ok and "Rao" in checks["signoff"].detail


# --- collections and letters -------------------------------------------------------------

def test_collections_stages_move_with_sent_and_promises():
    from closebook.collect import schedule
    inv = Invoice("A1", date(2026, 10, 1), "Acme Inc", "US", "USD", D("100"))
    b = Books([inv], [], [], [], LUT, date(2026, 11, 20))
    r = close(b)
    x = schedule(b, r)[0]                       # due 31 Oct (30 days, no history), 20 days late
    assert x.stage == "follow-up" and x.action_on == b.as_of and "{" not in x.body and "A1" in x.body
    sent = Decision("sent", code="follow-up", subject="A1", at="2026-11-20T10:00:00+00:00")
    y = schedule(b, r, [sent])[0]
    assert y.action_on == date(2026, 11, 30) and "final" in y.action           # due + 30 days
    later = Decision("promise", subject="A1", note="2026-11-25")
    z = schedule(b, r, [sent, later])[0]
    assert z.action_on == date(2026, 11, 26) and "promised" in z.action
    b.as_of = date(2026, 11, 28)
    w = schedule(b, close(b), [sent, later])[0]
    assert "not kept" in w.action and w.action_on == b.as_of


def test_fema_escalation_and_ad_bank_letter():
    from closebook.adbank import all_letters
    from closebook.collect import schedule
    inv = Invoice("X1", date(2025, 3, 3), "Kestrel Labs Ltd", "GB", "GBP", D("650"))
    b = Books([inv], [], [], [], [Lut("ARN", date(2024, 4, 1), date(2027, 3, 31))], date(2026, 11, 30))
    r = close(b)
    assert schedule(b, r)[0].stage == "escalate"
    (n, text), = all_letters(b, r, {"business": "Sample Exports", "ad_bank": "HDFC Bank, Fort"},
                             [Decision("sent", code="reminder", subject="X1", at="2026-01-10T00:00:00")])
    assert n == "X1" and "HDFC Bank, Fort" in text and "GBP 650.00 remains outstanding" in text
    assert "03 December 2025" in text and "sent a payment reminder on 10 January 2026" in text
    assert "[state the reason" in text and "escalate" not in text


# --- advances, on-account receipts, rupees against an export invoice ------------------------

def _b(invs, pays, **kw):
    return Books(invs, pays, [Fira("F" + p.payment_id, p.payment_id, p.currency, p.amount, p.amount_inr) for p in pays],
                 [], LUT, date(2026, 11, 30), **kw)


def _p(pid, d, amt, cur="USD", ref=None, payer="ACME INC"):
    a = D(amt)
    return Payment(pid, d, payer, cur, a, a * (1 if cur == "INR" else 84), D("0"), D("0"), "", "", ref)


def test_an_advance_links_to_the_one_invoice_raised_after_it():
    b = _b([Invoice("A1", date(2026, 5, 20), "Acme Inc", "US", "USD", D("700"))], [_p("p1", date(2026, 5, 10), "700")])
    assert [(l.invoice_number, l.method) for l in close(b).links] == [("A1", Method.ADVANCE)]


def test_an_advance_that_could_also_be_an_older_invoice_is_escalated():
    b = _b([Invoice("OLD", date(2026, 4, 20), "Acme Inc", "US", "USD", D("700")),
            Invoice("NEW", date(2026, 5, 20), "Acme Inc", "US", "USD", D("700"))], [_p("p1", date(2026, 5, 10), "700")])
    r = close(b)
    assert not r.links and (Code.AMBIGUOUS_MATCH, "p1") in {(e.code, e.subject) for e in r.exceptions}


def test_known_client_with_no_invoice_is_credit_on_account():
    b = _b([Invoice("A1", date(2026, 5, 1), "Acme Inc", "US", "USD", D("700"))], [_p("p1", date(2026, 5, 10), "123.37")])
    assert (Code.ON_ACCOUNT, "p1") in {(e.code, e.subject) for e in close(b).exceptions}
    b2 = _b([], [_p("p1", date(2026, 5, 10), "123.37", payer="Unknown Sender")])
    assert (Code.UNMATCHED_PAYMENT, "p1") in {(e.code, e.subject) for e in close(b2).exceptions}


def test_rupees_against_an_export_invoice_wait_for_a_person():
    inv = Invoice("E1", date(2026, 5, 1), "Acme Inc", "US", "USD", D("1000"))
    b = _b([inv], [_p("p1", date(2026, 5, 10), "84000", cur="INR", ref="E1")],
           ref_rates=rates(USD=[(date(2026, 5, 8), "84.10")]))
    r = close(b)
    e = next(e for e in r.exceptions if e.subject == "p1")
    assert e.code == Code.CURRENCY_MISMATCH and e.candidates == ("E1",) and "84,100.00" in e.detail
    assert (Code.NEEDS_REVIEW, "E1") in {(x.code, x.subject) for x in r.exceptions} and not r.links
    b.decisions = [Decision("link_fx", payment_id="p1", invoices=("E1",), by="Priya")]
    r2 = close(b)
    assert [(l.invoice_number, l.method, l.amount) for l in r2.links] == [("E1", Method.MANUAL_FX, D("1000"))]


def test_scorecard_still_has_no_wrong_links_with_every_new_case():
    from closebook.scorecard import score
    for seed in (101, 102, 103):
        g = generate(500, seed)
        sc = score(g, close(g.books))
        assert sc["links"]["fp"] == 0 and not sc["closed_but_not_clean"]
        assert sc["exceptions"]["by_code"].get("ON_ACCOUNT", {}).get("fn", 0) == 0
        assert sc["exceptions"]["by_code"].get("CURRENCY_MISMATCH", {}).get("fn", 0) == 0
