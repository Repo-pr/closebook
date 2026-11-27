"""Cash forecast: from habits, honest about what it cannot date, and measured on held-out data."""
from datetime import date, timedelta
from decimal import Decimal

from closebook.ask import answer
from closebook.forecast import BLOCKED, BUCKETS, LATE, Backtest, backtest, forecast
from closebook.models import Code
from closebook.reconcile import close
from closebook.synth import generate


def _month(seed=7):
    b = generate(120, seed).books
    return b, close(b)


def test_every_open_amount_is_placed_once():
    from closebook.analytics import open_amounts
    b, r = _month()
    fc = forecast(b, r)
    placed = [e.invoice for e in fc.items] + fc.left_out
    assert sorted(placed) == sorted(open_amounts(b, r))                         # nothing lost, nothing twice
    review = {e.subject for e in r.exceptions if e.code == Code.NEEDS_REVIEW}
    assert set(fc.left_out) == review & set(open_amounts(b, r))
    blocked = {e.subject for e in r.exceptions if e.code == Code.PAYMENT_BLOCKED}
    assert {e.invoice for e in fc.items if e.bucket == BLOCKED} == blocked - review


def test_dates_follow_the_client_habit_and_late_ones_get_no_date():
    b, r = _month()
    fc = forecast(b, r)
    inv = {i.number: i for i in b.invoices}
    for e in fc.items:
        if e.bucket in (LATE, BLOCKED):
            assert e.expected is None
        else:
            assert e.expected > b.as_of and Decimal("0") < e.likelihood <= 1
            # not due: dated by the habit itself; slightly past the habit: expected straight away
            assert e.not_due or e.expected == b.as_of + timedelta(days=1)
            assert f"{(e.expected - inv[e.invoice].issue_date).days} days" in e.basis or not e.not_due
    assert any(e.bucket == BUCKETS[0][2] for e in fc.items) and any(e.bucket == LATE for e in fc.items)


def test_inr_estimate_uses_only_rates_razorpay_applied():
    b, r = _month()
    fc = forecast(b, r)
    assert set(fc.rates) == {p.currency for p in b.payments if p.currency != "INR"}
    total, missing = fc.inr({"USD": Decimal("100"), "JPY": Decimal("5")})
    assert total == (Decimal("100") * fc.rates["USD"]).quantize(Decimal("0.01")) and missing == ["JPY"]


def test_backtest_on_held_out_payments():
    bt = Backtest()
    for seed in (1, 2, 3):
        backtest(generate(120, seed).books, [date(2026, 6, 30), date(2026, 7, 31)], into=bt)
    assert bt.cutoffs == 6 and bt.actual > 0
    assert bt.recall > 0.85 and bt.precision > 0.55 and abs(bt.amount_error) < 0.25


def test_ask_answers_forecast_questions_in_english_and_hinglish():
    b, r = _month()
    for q in ("How much cash do we expect next month?", "paisa kab aayega?", "cash flow forecast"):
        a = answer(q, b, r)
        assert a.tool == "forecast" and "expected in the next 30 days" in a.text and a.rows
