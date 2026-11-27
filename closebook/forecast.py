"""Cash expected in: when each open invoice is likely to be paid, from the client's own habit.

No model and no invented rate. For every open amount:

    habit      the client's median days from invoice to first payment, over
               payments already matched; a client with no history takes the
               median of all clients (said so on the row)
    expected   invoice date + habit. If that date has passed by no more than
               GRACE_DAYS, the money is expected in the next 30 days; if it
               passed longer ago the invoice is "late": real money, but no
               date can honestly be put on it
    left out   invoices that may already be paid (a candidate of an ambiguous
               payment) and invoices whose payment Razorpay refused, which
               cannot arrive until the account accepts the payment

Amounts stay in their currency. The INR total weights each amount by the client's record (the share of its
matured invoices it paid at all). An INR estimate is added only for currencies
Razorpay has already converted for this business, at the latest rate it
applied, and is labelled as such.

`backtest` measures the method honestly: hide every payment after a cut-off
date, forecast from what was known then, and compare with what actually came.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .models import Books, CloseResult, Code
from .reconcile import norm

GRACE_DAYS = 15
DEFAULT_LAG = 30
MIN_CLIENT = 2       # a client's own habit needs at least this many matched payments
MIN_ALL = 5          # the all-client median needs at least this many
BUCKETS = ((0, 30, "Next 30 days"), (31, 60, "31–60 days"), (61, 90, "61–90 days"), (91, 10**6, "Later"))
LATE, BLOCKED = "Late: no date", "Blocked by Razorpay"


@dataclass(frozen=True)
class Expected:
    invoice: str
    client: str
    currency: str
    amount: Decimal
    expected: Optional[date]     # None for late and blocked
    bucket: str
    basis: str
    likelihood: Decimal = Decimal("1")   # share of this client's matured invoices that were paid
    not_due: bool = False                # by the client's habit it would not have been paid yet


@dataclass
class Forecast:
    as_of: date
    items: list[Expected]
    rates: dict[str, Decimal]                       # currency -> latest rate Razorpay applied
    left_out: list[str] = field(default_factory=list)   # invoices that may already be paid

    def by_bucket(self, weighted: bool = False) -> dict[str, dict[str, Decimal]]:
        """Open amounts per bucket and currency; weighted by each client's record of paying, if asked."""
        out: dict[str, dict[str, Decimal]] = {b[2]: {} for b in BUCKETS}
        out[LATE], out[BLOCKED] = {}, {}
        for e in self.items:
            v = e.amount * e.likelihood if weighted else e.amount
            out[e.bucket][e.currency] = (out[e.bucket].get(e.currency, Decimal("0")) + v).quantize(Decimal("0.01"))
        return out

    def inr(self, amounts: dict[str, Decimal]) -> tuple[Decimal, list[str]]:
        """INR estimate at the latest applied rates, and the currencies it could not convert."""
        total, missing = Decimal("0"), []
        for cur, v in amounts.items():
            if cur == "INR":
                total += v
            elif cur in self.rates:
                total += v * self.rates[cur]
            else:
                missing.append(cur)
        return total.quantize(Decimal("0.01")), sorted(missing)

    def inr_by_bucket(self, weighted: bool = True) -> list[tuple[str, Decimal]]:
        bb = self.by_bucket(weighted)
        return [(b[2], self.inr(bb[b[2]])[0]) for b in BUCKETS]


def latest_rates(books: Books, upto: Optional[date] = None) -> dict[str, Decimal]:
    out: dict[str, tuple[date, str, Decimal]] = {}
    for p in books.payments:
        if p.currency == "INR" or not p.amount or (upto and p.created > upto):
            continue
        key = (p.created, p.payment_id)
        if p.currency not in out or key > out[p.currency][:2]:
            out[p.currency] = (p.created, p.payment_id, (p.amount_inr / p.amount).quantize(Decimal("0.0001")))
    return {c: v[2] for c, v in out.items()}


def habits(books: Books, res: CloseResult) -> tuple[dict[str, tuple[int, int]], Optional[int]]:
    """client (normalised) -> (median days to first payment, payments seen); and the all-client median."""
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    first: dict[str, date] = {}
    for l in res.links:
        d = pays[l.payment_id].created
        first[l.invoice_number] = min(first.get(l.invoice_number, d), d)
    lags: dict[str, list[int]] = defaultdict(list)
    for n, d in first.items():
        lags[norm(inv[n].client)].append((d - inv[n].issue_date).days)
    allv = [x for v in lags.values() for x in v]
    return ({c: (int(statistics.median(v)), len(v)) for c, v in lags.items() if len(v) >= MIN_CLIENT},
            int(statistics.median(allv)) if len(allv) >= MIN_ALL else None)


def reliability(books: Books, res: CloseResult, habit: dict[str, tuple[int, int]],
                overall: Optional[int]) -> tuple[dict[str, Decimal], Optional[Decimal]]:
    """Per client: of the invoices old enough to have been paid by habit plus GRACE_DAYS, the share
    that were paid at all. A client with fewer than three such invoices takes the all-client share."""
    paid = {l.invoice_number for l in res.links}
    seen: dict[str, list[bool]] = defaultdict(list)
    for i in books.invoices:
        lag = habit.get(norm(i.client), (overall if overall is not None else DEFAULT_LAG, 0))[0]
        if i.issue_date + timedelta(days=lag + GRACE_DAYS) <= books.as_of:
            seen[norm(i.client)].append(i.number in paid)
    allv = [x for v in seen.values() for x in v]
    base = (Decimal(sum(allv)) / len(allv)).quantize(Decimal("0.01")) if len(allv) >= MIN_ALL else None
    return ({c: (Decimal(sum(v)) / len(v)).quantize(Decimal("0.01")) for c, v in seen.items() if len(v) >= 3},
            base)


def forecast(books: Books, res: CloseResult) -> Forecast:
    from .analytics import open_amounts
    inv = {i.number: i for i in books.invoices}
    opened = open_amounts(books, res)
    review = {e.subject for e in res.exceptions if e.code == Code.NEEDS_REVIEW}
    blocked = {e.subject for e in res.exceptions if e.code == Code.PAYMENT_BLOCKED}
    habit, overall = habits(books, res)
    rel, rel_all = reliability(books, res, habit, overall)
    items, left_out = [], []
    for n, amt in sorted(opened.items(), key=lambda kv: (inv[kv[0]].issue_date, kv[0])):
        i = inv[n]
        if n in review:
            left_out.append(n)
            continue
        if n in blocked:
            items.append(Expected(n, i.client, i.currency, amt, None, BLOCKED,
                                  "Razorpay refused the client's payment; nothing can arrive until it accepts it"))
            continue
        h = habit.get(norm(i.client))
        if h:
            lag, basis = h[0], f"{i.client} usually pays in {h[0]} days ({h[1]} matched payments)"
        elif overall is not None:
            lag, basis = overall, f"no history for {i.client}: the all-client median of {overall} days"
        else:
            lag, basis = DEFAULT_LAG, (f"too little payment history to learn from: assumed {DEFAULT_LAG} days, "
                                       "a common export term")
        due = i.issue_date + timedelta(days=lag)
        if due < books.as_of - timedelta(days=GRACE_DAYS):
            items.append(Expected(n, i.client, i.currency, amt, None, LATE,
                                  f"{basis}; {(books.as_of - due).days} days past that, so no date is given"))
            continue
        when = max(due, books.as_of + timedelta(days=1))
        days = (when - books.as_of).days
        bucket = next(b[2] for b in BUCKETS if b[0] <= days <= b[1])
        own = rel.get(norm(i.client))
        like = own if own is not None else (rel_all if rel_all is not None else Decimal("1"))
        record = (f"pays {own:.0%} of its invoices" if own is not None else
                  f"no record yet, so the all-client {rel_all:.0%}" if rel_all is not None else
                  "no record yet, so counted in full")
        items.append(Expected(n, i.client, i.currency, amt, when, bucket, f"{basis}; {record}", like,
                              due > books.as_of))
    return Forecast(books.as_of, items, latest_rates(books, books.as_of), left_out)


# --- backtest ------------------------------------------------------------------

@dataclass
class Backtest:
    cutoffs: int = 0
    predicted: int = 0          # invoices forecast to be paid within the window
    actual: int = 0             # invoices actually paid within the window
    hits: int = 0               # in both
    predicted_amount: Decimal = Decimal("0")   # INR, weighted by each client's record, at the cut-off's rates
    actual_amount: Decimal = Decimal("0")

    @property
    def precision(self) -> float:
        return self.hits / self.predicted if self.predicted else 1.0

    @property
    def recall(self) -> float:
        return self.hits / self.actual if self.actual else 1.0

    @property
    def amount_error(self) -> float:
        """(forecast − actual) / actual, INR, all cut-offs together."""
        return float((self.predicted_amount - self.actual_amount) / self.actual_amount) if self.actual_amount else 0.0


def _as_known_on(books: Books, cutoff: date) -> Books:
    pays = [p for p in books.payments if p.created <= cutoff]
    kept = {p.payment_id for p in pays}
    return Books([i for i in books.invoices if i.issue_date <= cutoff], pays,
                 [f for f in books.firas if f.payment_id in kept], [b for b in books.bank if b.credit_date <= cutoff],
                 books.luts, cutoff, [a for a in books.attempts if a.created <= cutoff],
                 books.settlements, books.decisions)


def backtest(books: Books, cutoffs: list[date], window: int = 30, into: Optional[Backtest] = None) -> Backtest:
    """For each cut-off: forecast from the books as they stood, then check the next `window` days."""
    from .reconcile import close
    bt = into or Backtest()
    full = close(books)
    pays = {p.payment_id: p for p in books.payments}
    for cut in cutoffs:
        past = _as_known_on(books, cut)
        fc = forecast(past, close(past))
        rates = latest_rates(books, cut)
        predicted = {e.invoice: e for e in fc.items if e.bucket == BUCKETS[0][2]}
        open_then = {e.invoice for e in fc.items} | set(fc.left_out)
        actual: dict[str, Decimal] = defaultdict(Decimal)
        for l in full.links:
            p = pays[l.payment_id]
            if l.invoice_number in open_then and cut < p.created <= cut + timedelta(days=window):
                actual[l.invoice_number] += l.amount * (rates.get(p.currency, Decimal("0")) if p.currency != "INR" else 1)
        bt.cutoffs += 1
        bt.predicted += len(predicted)
        bt.actual += len(actual)
        bt.hits += len(set(predicted) & set(actual))
        bt.predicted_amount += fc.inr(fc.by_bucket(weighted=True)[BUCKETS[0][2]])[0]
        bt.actual_amount += sum(actual.values(), Decimal("0"))
    return bt
