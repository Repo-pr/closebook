"""Foreign-exchange gain or loss, and what is owed in rupees.

For every part of an export invoice paid in its own currency:

    booked     the amount at the reference rate on the invoice date (how the
               invoice sits in the books; your CA may use another basis and can
               supply those rates as the reference file instead)
    realised   what Razorpay actually converted it to (base_amount)
    gain/loss  realised − booked, split into two honest parts:
        market   amount × (reference on the payment date − reference on the invoice date)
                 the currency moved while the client took time to pay
        markup   realised − amount × reference on the payment date
                 what Razorpay's conversion cost against the reference (almost always a loss)

Open invoices are valued at the reference rate on the as-of date, with the
unrealised gain or loss since the invoice date. Every figure needs a reference
rate within a week of its date; a part without one is listed, not estimated.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from .models import Books, CloseResult, money


@dataclass(frozen=True)
class Realised:
    invoice: str
    client: str
    payment_id: str
    currency: str
    amount: Decimal
    invoice_date: date
    paid: date
    booked_rate: Decimal
    paid_ref_rate: Decimal
    applied_rate: Decimal
    booked_inr: Decimal
    realised_inr: Decimal
    market: Decimal
    markup: Decimal

    @property
    def gain(self) -> Decimal:
        return self.realised_inr - self.booked_inr


@dataclass(frozen=True)
class OpenValue:
    invoice: str
    client: str
    currency: str
    amount: Decimal
    booked_rate: Decimal
    today_rate: Decimal
    inr_today: Decimal
    unrealised: Decimal


@dataclass
class FxReport:
    as_of: date
    realised: list[Realised] = field(default_factory=list)
    open: list[OpenValue] = field(default_factory=list)
    no_rate: list[str] = field(default_factory=list)          # parts that could not be valued, and why
    source: str = ""
    period: Optional[tuple] = None                            # (start, end) of the realised part, if limited

    def total(self, attr: str) -> Decimal:
        return sum((getattr(r, attr) for r in self.realised), Decimal("0"))

    @property
    def gain(self) -> Decimal:
        return sum((r.gain for r in self.realised), Decimal("0"))

    @property
    def receivable_inr(self) -> Decimal:
        return sum((o.inr_today for o in self.open), Decimal("0"))

    @property
    def unrealised(self) -> Decimal:
        return sum((o.unrealised for o in self.open), Decimal("0"))

    def by_currency(self) -> dict[str, dict[str, Decimal]]:
        out: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
        for r in self.realised:
            out[r.currency]["gain"] += r.gain
            out[r.currency]["market"] += r.market
            out[r.currency]["markup"] += r.markup
        return {k: dict(v) for k, v in out.items()}


def report(books: Books, res: CloseResult, upto: Optional[date] = None,
           start: Optional[date] = None) -> FxReport:
    """Realised FX for payments dated start..upto (both optional); open invoices as of the as-of date.

    An advance (paid before the invoice) fixes the rate for that invoice, so it carries no exchange
    difference: it is booked at what was received (the Ind AS 21 Appendix B treatment; under AS 11,
    confirm with the CA). A payment in INR that a person confirmed settles a foreign-currency invoice
    is valued like any other realisation."""
    ref = books.ref_rates
    rep = FxReport(books.as_of, source=getattr(ref, "source", "") if ref else "")
    if not ref:
        rep.no_rate.append("no reference rates: add a rates file on the Data tab (RBI / FBIL reference rates)")
        return rep
    from .models import Method
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    by_pay: dict[str, list] = defaultdict(list)
    for l in res.links:
        by_pay[l.payment_id].append(l)
    for pid, ls in by_pay.items():
        p = pays.get(pid)
        if not p or not p.amount or (upto and p.created > upto) or (start and p.created < start):
            continue
        ls = [l for l in ls if inv.get(l.invoice_number) and inv[l.invoice_number].currency != "INR"
              and (p.currency == inv[l.invoice_number].currency or l.method == Method.MANUAL_FX)]
        if not ls:
            continue
        # The INR Razorpay reported for the payment, shared over its invoices to the paisa
        # (the last share takes the rounding), so the parts add back to base_amount exactly.
        if any(l.method == Method.MANUAL_FX for l in ls):
            kept = p.amount_inr * p.net / p.amount
        else:
            kept = p.amount_inr * min(sum((l.amount for l in ls), Decimal("0")), p.amount) / p.amount
        weights = [l.amount for l in ls]
        total_w = sum(weights, Decimal("0"))
        shares = [money(kept * w / total_w) for w in weights]
        shares[-1] += money(kept) - sum(shares, Decimal("0"))
        for l, realised in zip(ls, shares):
            i = inv[l.invoice_number]
            b, t = ref.rate(i.currency, i.issue_date), ref.rate(i.currency, p.created)
            if b is None or t is None:
                rep.no_rate.append(f"{l.invoice_number} / {pid}: no {i.currency} reference rate near "
                                   f"{i.issue_date if b is None else p.created}")
                continue
            applied = (realised / l.amount).quantize(Decimal("0.0001"))
            at_ref = money(l.amount * t)
            if l.method == Method.ADVANCE:          # the advance fixed the rate: no exchange difference
                rep.realised.append(Realised(i.number, i.client, pid, i.currency, l.amount, i.issue_date, p.created,
                                             applied, t, applied, realised, realised, Decimal("0"), Decimal("0")))
                continue
            booked = money(l.amount * b)
            rep.realised.append(Realised(i.number, i.client, pid, i.currency, l.amount, i.issue_date,
                                         p.created, b, t, applied, booked, realised,
                                         at_ref - booked, realised - at_ref))
    from .analytics import open_amounts
    for n, amt in sorted(open_amounts(books, res).items()):
        i = inv[n]
        if i.currency == "INR":
            continue
        b, t = ref.rate(i.currency, i.issue_date), ref.rate(i.currency, books.as_of)
        if b is None or t is None:
            rep.no_rate.append(f"{n}: no {i.currency} reference rate near "
                               f"{i.issue_date if b is None else books.as_of}")
            continue
        rep.open.append(OpenValue(n, i.client, i.currency, amt, b, t, money(amt * t), money(amt * (t - b))))
    return rep


def rows(rep: FxReport) -> list[dict]:
    return [{"invoice": r.invoice, "client": r.client, "payment": r.payment_id, "currency": r.currency,
             "amount": r.amount, "invoice_date": r.invoice_date.isoformat(), "paid": r.paid.isoformat(),
             "booked_rate": r.booked_rate, "reference_rate_on_payment": r.paid_ref_rate,
             "razorpay_rate": r.applied_rate, "booked_inr": r.booked_inr, "realised_inr": r.realised_inr,
             "gain_loss_inr": r.gain, "of_which_market": r.market, "of_which_razorpay_markup": r.markup}
            for r in rep.realised]


def quarter_report(books: Books, res: CloseResult) -> FxReport:
    """Realised FX for the quarter of the as-of date, the period the Overview and Ask speak about."""
    from .refund import quarter
    start, end = quarter(books.as_of)
    r = report(books, res, end, start)
    r.period = (start, end)
    return r
