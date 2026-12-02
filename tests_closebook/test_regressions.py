"""Regression tests for the bugs found in review: each failed before its fix."""
from datetime import date
from decimal import Decimal

from closebook.models import BankCredit, Books, Code, Decision, Fira, Invoice, Lut, Method, Payment
from closebook.reconcile import close
from closebook.store import Store, write_sample

from test_controls import LUT, one_invoice_paid, rates

D = Decimal


def _inr_paid():
    """An export invoice of USD 1,000 settled in rupees, linked by a person with link_fx."""
    inv = Invoice("E1", date(2026, 5, 1), "Acme Inc", "US", "USD", D("1000"))
    p = Payment("p1", date(2026, 5, 10), "ACME INC", "INR", D("84000"), D("84000"), D("0"), D("0"), "", "", "E1")
    b = Books([inv], [p], [Fira("F1", "p1", "INR", D("84000"), D("84000"))], [], LUT, date(2026, 5, 31),
              ref_rates=rates(USD=[(date(2026, 5, 1), "85"), (date(2026, 5, 10), "84.10")]))
    b.decisions = [Decision("link_fx", payment_id="p1", invoices=("E1",), by="Priya")]
    return b, close(b)


def test_link_fx_clears_the_invoice_in_tally_and_counts_in_fx():
    from closebook.fx import report
    from closebook.tally import vouchers
    b, r = _inr_paid()
    assert [l.method for l in r.links] == [Method.MANUAL_FX]
    vs = vouchers(b, r, {"post_fx": True})
    assert all(v.balanced for v in vs)
    client = sum(e.amount for v in vs for e in v.entries if e.ledger == "Acme Inc")
    assert client == D("-85000.00")                     # booked at 85: receipt 84,000 plus a loss of 1,000
    x = report(b, r).realised
    assert len(x) == 1 and x[0].gain == D("-1000.00")


def test_latest_of_link_and_link_fx_wins():
    b, _ = _inr_paid()
    # a plain link is refused across currencies; whichever decision is latest is the one that counts
    b.decisions = [Decision("link", payment_id="p1", invoices=("E1",)),
                   Decision("link_fx", payment_id="p1", invoices=("E1",))]
    assert [l.method for l in close(b).links] == [Method.MANUAL_FX]
    b.decisions = list(reversed(b.decisions))
    r = close(b)
    assert not r.links and "p1" in {e.subject for e in r.exceptions}


def test_fx_shares_sum_to_the_paisa_over_a_split_payment():
    from closebook.fx import report
    invs = [Invoice(f"E{n}", date(2026, 3, 2), "Acme Inc", "US", "USD", D("333.33")) for n in (1, 2, 3)]
    total = D("999.99")
    p = Payment("p1", date(2026, 4, 1), "ACME INC", "USD", total, D("84123.45"), D("0"), D("0"), "", "", None)
    b = Books(invs, [p], [Fira("F1", "p1", "USD", total, p.amount_inr)], [], LUT, date(2026, 4, 30),
              ref_rates=rates(USD=[(date(2026, 3, 2), "85"), (date(2026, 4, 1), "84")]))
    b.decisions = [Decision("link", payment_id="p1", invoices=("E1", "E2", "E3"))]
    rs = report(b, close(b)).realised
    assert len(rs) == 3 and sum(x.realised_inr for x in rs) == D("84123.45")


def test_fx_report_honours_its_period():
    from closebook.fx import report
    b, r = one_invoice_paid()
    assert report(b, r, date(2026, 4, 30), date(2026, 4, 1)).realised
    assert not report(b, r, date(2026, 3, 31), date(2026, 1, 1)).realised
    assert report(b, r, date(2026, 3, 31), date(2026, 1, 1)).open == report(b, r).open


def test_lock_blocks_an_undo_and_a_relink_of_what_it_closed(tmp_path):
    from closebook.period import touches_locked, undo_touches_locked
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    link = next(l for l in r.links if l.invoice_number and l.method is not Method.ADVANCE)
    inv = next(i for i in b.invoices if i.number == link.invoice_number)
    m = inv.issue_date.strftime("%Y-%m")
    dec = s.record(Decision("not_revenue", payment_id=link.payment_id, subject=link.payment_id))
    s.record(Decision("lock", subject=m))
    active = s.active_decisions()
    # relinking that payment elsewhere would reopen the invoice it settles now
    assert touches_locked(b, active, link.payment_id, ("ELSEWHERE",), res=r) == m
    assert undo_touches_locked(b, active, dec, r) in (m, inv.issue_date.strftime("%Y-%m"),
                                                    next(p for p in b.payments
                                                         if p.payment_id == link.payment_id).created.strftime("%Y-%m"))
    assert undo_touches_locked(b, active, Decision("lock", subject=m), r) == ""


def test_collections_after_a_broken_promise_and_a_new_letter():
    from closebook.collect import schedule
    inv = Invoice("A1", date(2026, 10, 1), "Acme Inc", "US", "USD", D("100"))
    b = Books([inv], [], [], [], LUT, date(2026, 11, 28))
    r = close(b)
    promise = Decision("promise", subject="A1", note="2026-11-25", at="2026-11-20T10:00:00+00:00")
    assert "not kept" in schedule(b, r, [promise])[0].action
    again = Decision("sent", code="final", subject="A1", at="2026-11-27T10:00:00+00:00")
    x = schedule(b, r, [promise, again])[0]
    assert "not kept" not in x.action and x.action_on > b.as_of     # back on the schedule, not repeated today
    assert x.stage == "final" and "follow-up" not in x.action      # never steps back to a softer message


def test_escalated_invoice_with_letter_sent_waits_for_follow_up():
    from closebook.collect import schedule
    inv = Invoice("X1", date(2025, 3, 3), "Kestrel Labs Ltd", "GB", "GBP", D("650"))
    b = Books([inv], [], [], [], [Lut("ARN", date(2024, 4, 1), date(2027, 3, 31))], date(2026, 11, 30))
    r = close(b)
    sent = Decision("sent", code="escalate", subject="X1", at="2026-11-25T00:00:00+00:00")
    x = schedule(b, r, [sent])[0]
    assert x.stage == "escalate" and x.action_on == date(2026, 12, 9)


def test_refund_puts_an_advance_in_the_period_of_its_invoice():
    from closebook.refund import build
    inv = Invoice("A1", date(2026, 7, 5), "Acme Inc", "US", "USD", D("700"))
    p = Payment("p1", date(2026, 6, 20), "ACME INC", "USD", D("700"), D("58800"), D("0"), D("0"), "s1", "U1", None)
    b = Books([inv], [p], [Fira("F1", "p1", "USD", D("700"), D("58800"))],
              [BankCredit(date(2026, 6, 22), "U1", D("58800"))], LUT, date(2026, 9, 30))
    r = close(b)
    assert [l.method for l in r.links] == [Method.ADVANCE]
    assert not build(b, r, date(2026, 4, 1), date(2026, 6, 30)).rows
    assert [x.invoice for x in build(b, r, date(2026, 7, 1), date(2026, 9, 30)).rows] == ["A1"]


def test_settlement_delay_is_counted_in_working_days():
    from closebook.audit import _working_days
    assert _working_days(date(2026, 11, 27), date(2026, 11, 30)) == 1    # Friday to Monday
    assert _working_days(date(2026, 11, 23), date(2026, 12, 2)) == 7


def test_memo_is_recomputed_with_the_books_it_belongs_to(tmp_path):
    from closebook import web
    write_sample(tmp_path)
    app = web.App(tmp_path)
    b1, _ = app.books_close()
    n1 = app.memo("count", lambda b, r: len(b.decisions))
    assert app.memo("count", lambda b, r: -1) == n1                  # cached
    Store(tmp_path).record(Decision("lock", subject="2026-01"))
    b2, _ = app.books_close()
    assert b2 is not b1
    assert app.memo("count", lambda b, r: len(b.decisions)) == len(b2.decisions)


def test_month_checklist_only_counts_fema_dates_in_that_month():
    from closebook.period import checklist
    inv = Invoice("X1", date(2025, 3, 3), "Kestrel Labs Ltd", "GB", "GBP", D("650"))   # fell due Dec 2025
    b = Books([inv], [], [], [], [Lut("ARN", date(2024, 4, 1), date(2027, 3, 31))], date(2026, 11, 30))
    r = close(b)
    assert (Code.REALISATION_OVERDUE, "X1") in {(e.code, e.subject) for e in r.exceptions}
    nov = {c.key: c for c in checklist(b, r, "2026-11")}
    dec = {c.key: c for c in checklist(b, r, "2025-12")}
    assert nov["fema"].ok and not dec["fema"].ok


def test_courtesy_note_waits_until_just_before_the_due_date():
    from closebook.collect import COURTESY_DAYS, schedule
    inv = Invoice("A1", date(2026, 11, 20), "Acme Inc", "US", "USD", D("100"))
    b = Books([inv], [], [], [], LUT, date(2026, 11, 22))
    x = schedule(b, close(b))[0]                       # due 20 Dec with no history (30 days)
    assert x.stage == "courtesy" and x.action_on == x.due - __import__("datetime").timedelta(days=COURTESY_DAYS)


def test_pack_built_before_a_later_decision_is_stale(tmp_path):
    import os
    from closebook.period import checklist
    write_sample(tmp_path)
    s = Store(tmp_path)
    b = s.books(as_of=date(2026, 11, 30))
    r = close(b)
    (tmp_path / "pack").mkdir(exist_ok=True)
    (tmp_path / "pack" / "summary.md").write_text("# Closebook pack as of 2026-11-30\n", encoding="utf-8")
    os.utime(tmp_path / "pack" / "summary.md", (0, 0))           # built long ago
    assert checklist(b, r, "2026-11", tmp_path, ())[-2].ok
    s.record(Decision("not_revenue", payment_id="pay_x", subject="pay_x"))
    c = {x.key: x for x in checklist(b, r, "2026-11", tmp_path, tuple(s.active_decisions()))}
    assert not c["pack"].ok and "again" in c["pack"].detail


def test_scorecard_lists_what_it_left_open_and_every_count_is_accounted_for():
    from closebook.scorecard import markdown, run
    rep = run(120, [1, 2])
    for code, n in rep["queue"].items():
        if code in rep["found"]:
            # every raised exception is either a planted problem found, or sits on an item held for a person
            assert n == rep["found"][code] + rep["held_codes"].get(code, 0), code
    assert sum(rep["escalated_why"].values()) == rep["escalated_payments"]
    assert rep["clean_open"]["total"] == rep["truly_clean"] - rep["auto_closed"]     # no false closes, so exact
    assert rep["clean_open"]["total"] == rep["clean_open"]["held_by_escalation"] + sum(rep["clean_open"]["other"].values())
    md = markdown(rep)
    assert "What Closebook did not resolve on its own" in md and "| Wrong |" in md
