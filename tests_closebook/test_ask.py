"""Ask, the month note, the suggestion and the dashboard numbers."""
from decimal import Decimal

import pytest

from closebook.analytics import open_amounts, overview, svg_columns, svg_donut, svg_stacked
from closebook.ask import TOOLS, answer, month_note, route
from closebook.models import group_in
from closebook.reconcile import close
from closebook.suggest import suggestions
from closebook.synth import generate


@pytest.fixture(scope="module")
def month():
    g = generate(120, 7)
    return g, g.books, close(g.books)


@pytest.mark.parametrize("q,tool", [
    ("How much does Acme owe us?", "client"), ("Which FEMA deadlines are coming up?", "deadlines"),
    ("How much did we pay Razorpay in fees?", "fees"), ("How much came in each month?", "received"),
    ("What needs my attention?", "queue"), ("Kestrel ka kitna baki hai?", "client"),
    ("total outstanding?", "outstanding"),
])
def test_router(month, q, tool):
    _, b, _ = month
    assert route(q, b)[0] == tool


def test_invoice_question_uses_a_real_invoice(month):
    _, b, r = month
    n = b.invoices[5].number
    a = answer(f"where is {n.lower()}?", b, r)
    assert a.tool == "invoice" and a.arg == n and n in a.text


def test_outstanding_matches_the_close(month):
    _, b, r = month
    a = answer("total outstanding", b, r)
    ov = overview(b, r)
    for cur, v in ov.outstanding.items():
        assert f"{cur} {v:,.2f}" in a.text
    assert sum(open_amounts(b, r).values()) == sum(ov.outstanding.values())


def test_model_can_only_choose_never_state(month):
    _, b, r = month
    client = b.invoices[0].client
    a = answer("anything", b, r, lambda s, u: f'{{"tool": "client", "arg": "{client}"}}')
    assert a.understood_by == "model" and a.tool == "client" and a.arg == client
    for bad in ('{"tool": "transfer_money", "arg": ""}', '{"tool": "invoice", "arg": "FAKE-1"}',
                'The answer is USD 5,000', "not json"):
        a = answer("How much did we pay Razorpay in fees?", b, r, lambda s, u, x=bad: x)
        assert a.understood_by == "keywords" and a.tool == "fees"


def test_month_note_template_and_guarded_rewrite(month):
    _, b, r = month
    text, by = month_note(b, r)
    assert by == "template" and "closed" in text and "{{" not in text
    good = lambda s, u: u.split("Note:\n", 1)[1].replace("are closed", "have been closed")  # noqa: E731
    text, by = month_note(b, r, rewrite=good)
    assert by.startswith("model") and "{{" not in text and "have been closed" in text
    swapped = lambda s, u: u.split("Note:\n", 1)[1].replace("{{F1}} of {{F2}}", "{{F2}} of {{F1}}")  # noqa: E731
    assert month_note(b, r, rewrite=swapped)[1] == "template"
    bad = lambda s, u: "Closed 64 of 120, nice."  # noqa: E731
    assert month_note(b, r, rewrite=bad)[1] == "template"


def test_suggestions_are_never_links_and_high_confidence_is_reliable():
    right = total = 0
    for seed in (1, 2, 3, 4, 5):
        g = generate(120, seed)
        r = close(g.books)
        for pid, s in suggestions(g.books, r).items():
            assert pid not in {l.payment_id for l in r.links}
            if s.confidence == "high":
                total += 1
                right += tuple(sorted(s.invoices)) == tuple(sorted(i for p, i in g.truth.links if p == pid))
    assert total and right == total


def test_indian_grouping_and_charts(month):
    _, b, r = month
    assert group_in(Decimal("3664994049.5")) == "3,66,49,94,049.50"
    ov = overview(b, r)
    for svg in (svg_columns(ov.receipts_by_month), svg_stacked(ov.ageing), svg_donut(ov.closed, ov.invoices)):
        assert svg.startswith("<svg") and "<script" not in svg
    assert set(TOOLS) >= {"outstanding", "deadlines", "client", "invoice", "fees", "received", "queue"}


def test_stuck_close_month_and_out_of_scope_questions_are_answered():
    from closebook import web
    from closebook.ask import answer
    app = web.App(None, demo=True)
    b, r = app.books_close()
    for q in ["Which invoices are stuck?", "kitne paise fase hai", "paise kaha atke hai"]:
        a = answer(q, b, r)
        assert a.tool == "stuck" and a.rows and "cannot close yet" in a.text
    a = answer("which invoices are stuck?", b, r)
    assert sum(x["Invoices"] for x in a.rows) == len(b.invoices) - len(r.closed)    # every open invoice, once
    for q, m in [("Is November locked?", "2026-11"), ("October checklist", "2026-10"), ("2026-09 close", "2026-09"),
                 ("last month ka close", "2026-10"), ("how did september go", "2026-09")]:
        a = answer(q, b, r)
        assert (a.tool, a.arg) == ("close", m), q
        assert "not locked" in a.text and not any(x["Check"].startswith("Razorpay data") for x in a.rows)
    for q in ["How much TDS?", "GST payable this month?", "profit this year"]:
        a = answer(q, b, r)
        assert a.tool == "help" and "does not compute" in a.text
    assert answer("May I see the queue", b, r).tool == "queue"          # "may" is not the month here
    assert answer("How much did we pay Razorpay in fees?", b, r).tool == "fees"
