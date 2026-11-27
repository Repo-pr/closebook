"""A suggested answer for an ambiguous payment. A suggestion, never a link.

When several invoices (or sets of invoices) explain a payment equally on amount,
the client's own habit usually breaks the tie: most clients pay a similar
number of days after the invoice date. Closebook ranks each explanation by how
close its payment lag is to that client's median lag from payments already
matched with certainty, and shows its working. A person still clicks Link.

Confidence is "high" only when the best explanation beats the next by at least
MARGIN_DAYS *and* no other ambiguous payment competes for the same invoices.
Two payments competing for one client's invoices are how an out-of-order
payment looks, and habit cannot tell which came first; those stay "low".
The scorecard reports how often each confidence level is right.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .models import Books, CloseResult, Code, Method
from .reconcile import norm

MARGIN_DAYS = 7
MAX_EXPLANATIONS = 400


def _sums(cands, target, limit, max_size=4, budget=200_000) -> list[tuple]:
    """Sets of 2..max_size candidates summing to target: pruned depth-first search, bounded."""
    pool = sorted((c for c in cands if 0 < c.amount < target), key=lambda c: (c.amount, c.number))
    out: list[tuple] = []
    steps = 0

    def walk(start, chosen, total):
        nonlocal steps
        for k in range(start, len(pool)):
            steps += 1
            if steps > budget or len(out) >= limit:
                return
            t = total + pool[k].amount
            if t > target:
                return
            if t == target and chosen:
                out.append(tuple(chosen + [pool[k]]))
            elif len(chosen) + 1 < max_size:
                walk(k + 1, chosen + [pool[k]], t)
    walk(0, [], Decimal("0"))
    return out


@dataclass(frozen=True)
class Suggestion:
    payment_id: str
    invoices: tuple[str, ...]
    confidence: str            # "high" or "low"
    reason: str
    runner_up: tuple[str, ...] = ()


def _client_lags(books: Books, res: CloseResult) -> dict[str, list[int]]:
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    lags: dict[str, list[int]] = {}
    for l in res.links:
        if l.method in (Method.REF_EXACT, Method.REF_AMOUNT_DIFFERS, Method.CLIENT_AMOUNT_WINDOW, Method.MANUAL):
            i = inv[l.invoice_number]
            lags.setdefault(norm(i.client), []).append((pays[l.payment_id].created - i.issue_date).days)
    return lags


def suggestions(books: Books, res: CloseResult) -> dict[str, Suggestion]:
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    lags = _client_lags(books, res)
    amb = {e.subject: set(e.candidates) for e in res.exceptions if e.code == Code.AMBIGUOUS_MATCH}
    out: dict[str, Suggestion] = {}
    for e in res.exceptions:
        if e.code != Code.AMBIGUOUS_MATCH or e.subject not in pays:
            continue
        p = pays[e.subject]
        cands = [inv[n] for n in e.candidates if n in inv]
        if not cands:
            continue
        explanations: list[tuple] = [(c,) for c in cands if c.amount == p.net]
        explanations += _sums(cands, p.net, MAX_EXPLANATIONS)
        if not explanations:
            continue
        history = lags.get(norm(cands[0].client), [])
        if history:
            typical = statistics.median(history)

            def score(ex):
                return (statistics.mean(abs((p.created - c.issue_date).days - typical) for c in ex),
                        min(c.issue_date for c in ex))
        else:
            typical = None

            def score(ex):   # no history: oldest first, the ordinary convention
                return (0, min(c.issue_date for c in ex))
        ranked = sorted(explanations, key=score)
        best = ranked[0]
        second = ranked[1] if len(ranked) > 1 else None
        margin = (score(second)[0] - score(best)[0]) if second and typical is not None else 0
        rivals = sorted(q for q in amb if q != p.payment_id and amb[q] & amb[p.payment_id])
        conf = ("high" if typical is not None and not rivals and (second is None or margin >= MARGIN_DAYS)
                else "low")
        lag_txt = ", ".join(f"{c.number} paid {(p.created - c.issue_date).days} days after issue" for c in best)
        if typical is not None:
            reason = (f"{lag_txt}; {cands[0].client} usually pays in {typical:.0f} days "
                      f"({len(history)} matched payments)")
            if second is not None:
                reason += f"; next best is {margin:.0f} days further from that habit"
        else:
            reason = f"{lag_txt}; no payment history for this client, so the oldest open invoice is suggested"
        if rivals:
            reason += (f"; low confidence: {', '.join(rivals[:3])} "
                       f"{'competes' if len(rivals) == 1 else 'compete'} for the same invoices, "
                       "which is how an out-of-order payment looks")
        out[p.payment_id] = Suggestion(p.payment_id, tuple(c.number for c in best), conf, reason,
                                       tuple(c.number for c in second) if second else ())
    return out
