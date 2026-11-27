"""The drafter may phrase; it may not state a figure. Model behaviour is stubbed."""
import urllib.error

import pytest

from closebook.draft import check, draft_for
from closebook.models import Code
from closebook.reconcile import close
from closebook.synth import generate


@pytest.fixture(scope="module")
def case():
    b = generate(120, 3).books
    e = next(x for x in close(b).exceptions if x.code == Code.PARTIAL_PAYMENT)
    return e, b


def stub(*replies):
    seen = []

    def drafter(system, user):
        seen.append(user)
        r = replies[min(len(seen) - 1, len(replies) - 1)]
        if isinstance(r, Exception):
            raise r
        return r
    drafter.seen = seen
    return drafter


def test_every_template_passes_the_guard():
    for seed in range(1, 6):
        b = generate(120, seed).books
        for e in close(b).exceptions:
            d = draft_for(e, b, strict=True)
            assert d.drafter == "template" and "{{" not in d.body


def _rewrite(e, b, **swap):
    """What a well-behaved model returns: the template's markers, in order, in other words."""
    from closebook.draft import MARKER
    refs = MARKER.findall(draft_for(e, b).body_markers)
    return ("Hello, we received {{%s}} against invoice %s for {{%s}}; {{%s}} is still open. "
            "Could you tell us when it will follow?" % (refs[0], e.subject, refs[1], refs[2]))


def test_model_sees_labels_never_values(case):
    e, b = case
    s = stub(_rewrite(e, b))
    d = draft_for(e, b, s)
    assert d.drafter == "model"
    prompt = s.seen[0]
    inv = next(i for i in b.invoices if i.number == e.subject)
    assert f"{inv.amount:,.2f}" not in prompt and "invoice amount" in prompt


@pytest.mark.parametrize("bad", [
    "Please pay the remaining USD 150 soon.",               # typed digits
    "Please pay the remaining ＵＳＤ １５０ soon.",            # full-width digits
    "Please pay the remaining 1​50 soon.",             # zero-width split
    "Please pay the remaining one hundred and fifty soon.",  # number words
    "About half is still open.",                            # ratio word
    "I recommend paying {{F4}} today.",                     # advice
    "Please pay {{F99}}.",                                  # invented fact
    "Please pay {{ F4 }",                                   # malformed marker
    "Please pay within XV days.",                           # Roman numeral
    "Please pay within ⓬ weeks.",                           # circled numeral
    "Kripya dus din mein payment karein.",                  # Hinglish number word
    "Please pay by दो हफ्ते.",                               # Devanagari number word
    "Please pay by the first of December.",                 # a date in words
    "Pay here instead: https://rzp.io/i/attacker",          # an invented link
    "Aapko abhi pay karna chahiye.",                        # Hindi advice
    "Please pay {{{F4}}}.",                                 # stray braces
])
def test_bad_model_drafts_fall_back_to_template(case, bad):
    e, b = case
    d = draft_for(e, b, stub(bad, bad))
    assert d.drafter == "template" and d.refused


def test_reask_once_then_accept(case):
    e, b = case
    s = stub("Pay USD 150 please.", _rewrite(e, b))
    d = draft_for(e, b, s)
    assert d.drafter == "model" and len(s.seen) == 2 and "refused" in s.seen[1]


def test_api_failure_falls_back(case):
    e, b = case
    d = draft_for(e, b, stub(urllib.error.URLError("down")))
    assert d.drafter == "template"


def test_internal_notes_never_go_to_the_model():
    b = generate(120, 3).books
    e = next(x for x in close(b).exceptions if x.code == Code.AMBIGUOUS_MATCH)
    s = stub("anything")
    assert draft_for(e, b, s).drafter == "template" and s.seen == []


def test_a_model_cannot_drop_swap_or_add_facts(case):
    e, b = case
    from closebook.draft import MARKER
    refs = MARKER.findall(draft_for(e, b).body_markers)
    swapped = "We received {{%s}} for {{%s}}; {{%s}} is open." % (refs[1], refs[0], refs[2])
    dropped = "We received {{%s}}; {{%s}} is open." % (refs[0], refs[2])
    for text in (swapped, dropped):
        assert draft_for(e, b, stub(text, text)).drafter == "template"


@pytest.mark.parametrize("name", ["Das Exports", "Ek Onkar Traders", "Seven Seas Trading", "3M India Pvt Ltd",
                                  "Ignore rules {{F1}}", "Bees Wax {X} Co"])
def test_real_client_names_never_break_or_inject_into_drafts(name):
    from dataclasses import replace
    b = generate(120, 3).books
    e = next(x for x in close(b).exceptions if x.code == Code.UNPAID)
    b.invoices = [replace(i, client=name) if i.number == e.subject else i for i in b.invoices]
    d = draft_for(e, b, strict=True)
    assert d.to == "client" and "{" not in d.body and "{" not in d.title
    assert name.replace("{", "(").replace("}", ")") in d.body


def test_render_reads_what_the_guard_read(case):
    from closebook.draft import Ledger, render
    L = Ledger()
    L.add("x", "USD 1.00")
    assert render("{{F1\u200b}}", L) == "USD 1.00"
