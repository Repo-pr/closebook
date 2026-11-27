"""Razorpay audit: money to recover or question, found in Razorpay's own data.

    fee rate     each payment's fee before GST, as a share of the gross INR. With a
                 contract in data/config.json ("razorpay_contract"), anything above
                 the contracted rate is an overcharge, with its GST. Without one,
                 payments well above this business's own usual rate for the same
                 kind of payment (domestic / international) are listed to check.
    GST on fee   must be 18% of the fee before GST; a difference is listed.
    FX markup    what Razorpay's conversion cost against the reference rate on the
                 payment date (needs reference rates; see fx.py).
    settlement   days from payment to the bank credit that paid it out, against the
                 expected days in the contract (defaults below). Late ones are listed.

Nothing here is a claim against Razorpay by itself: it is the evidence for one,
payment by payment, for you or your CA to raise.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from decimal import Decimal

from .models import Books, CloseResult, money

GST_RATE = Decimal("0.18")
TOLERANCE_PP = Decimal("0.05")     # percentage points above the expected rate before a payment is listed
DEFAULT_SETTLEMENT_DAYS = {"domestic": 3, "international": 7}     # working days


@dataclass(frozen=True)
class Finding:
    kind: str           # overcharge, above_usual, gst, late_settlement, fx_markup
    payment_id: str
    detail: str
    inr: Decimal        # money at stake, INR (0 where it is time, not money)


@dataclass
class Audit:
    findings: list[Finding] = field(default_factory=list)
    effective: dict[str, Decimal] = field(default_factory=dict)   # kind -> median fee % before GST
    contract: dict = field(default_factory=dict)
    fx_markup_inr: Decimal = Decimal("0")
    fx_markup_pct: Decimal | None = None
    settlement_days: dict[str, float] = field(default_factory=dict)

    def total(self, kind: str) -> Decimal:
        return sum((f.inr for f in self.findings if f.kind == kind), Decimal("0"))

    def count(self, kind: str) -> int:
        return sum(1 for f in self.findings if f.kind == kind)


def _working_days(a, b) -> int:
    """Monday-to-Friday days after a up to and including b: settlement is counted in working days.
    Bank holidays are not known here, so a holiday can still make a settlement look a day late."""
    from datetime import timedelta
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def _kind(p) -> str:
    return "domestic" if p.currency == "INR" else "international"


def run(books: Books, res: CloseResult, contract: dict | None = None) -> Audit:
    contract = contract or {}
    a = Audit(contract=contract)
    pays = [p for p in books.payments if p.amount_inr > 0 and p.fee > 0]
    pct = {p.payment_id: (p.fee - p.tax) / p.amount_inr * 100 for p in pays}
    for k in ("domestic", "international"):
        vals = [pct[p.payment_id] for p in pays if _kind(p) == k]
        if vals:
            a.effective[k] = Decimal(statistics.median(vals)).quantize(Decimal("0.01"))
    for p in pays:
        k = _kind(p)
        agreed = contract.get(f"{k}_pct")
        have = pct[p.payment_id]
        if agreed is not None:
            limit = Decimal(str(agreed))
            if have > limit + TOLERANCE_PP:
                extra = money(p.amount_inr * (have - limit) / 100)
                a.findings.append(Finding("overcharge", p.payment_id,
                                          f"fee {have:.2f}% before GST against {limit:.2f}% agreed, on INR "
                                          f"{p.amount_inr:,.2f}", money(extra * (1 + GST_RATE))))
        elif k in a.effective and have > a.effective[k] + Decimal("0.25"):
            a.findings.append(Finding("above_usual", p.payment_id,
                                      f"fee {have:.2f}% before GST; this business usually pays "
                                      f"{a.effective[k]:.2f}% on {k} payments",
                                      money(p.amount_inr * (have - a.effective[k]) / 100 * (1 + GST_RATE))))
        base = p.fee - p.tax
        if abs(p.tax - money(base * GST_RATE)) > Decimal("0.02"):
            a.findings.append(Finding("gst", p.payment_id,
                                      f"GST on the fee is INR {p.tax} where 18% of INR {base} is "
                                      f"INR {money(base * GST_RATE)}", abs(p.tax - money(base * GST_RATE))))
    # settlement speed: payment date to the bank line that paid it out
    expected = {**DEFAULT_SETTLEMENT_DAYS, **(contract.get("settlement_days") or {})}
    lags: dict[str, list[int]] = {"domestic": [], "international": []}
    for p in books.payments:
        line = res.banked.get(p.settlement_id)
        if line is None:
            continue
        days = _working_days(p.created, line.credit_date)
        lags[_kind(p)].append(days)
        if days > int(expected[_kind(p)]):
            a.findings.append(Finding("late_settlement", p.payment_id,
                                      f"reached the bank {days} working days after payment; expected "
                                      f"within {expected[_kind(p)]}", Decimal("0")))
    a.settlement_days = {k: round(statistics.median(v), 1) for k, v in lags.items() if v}
    # FX markup, from the reference rates
    from .fx import report
    fx = report(books, res)
    if fx.realised:
        a.fx_markup_inr = fx.total("markup")
        at_ref = sum((r.amount * r.paid_ref_rate for r in fx.realised), Decimal("0"))
        a.fx_markup_pct = (-a.fx_markup_inr / at_ref * 100).quantize(Decimal("0.01")) if at_ref else None
        for r in fx.realised:
            if r.paid_ref_rate and (r.paid_ref_rate - r.applied_rate) / r.paid_ref_rate > Decimal("0.02"):
                a.findings.append(Finding("fx_markup", r.payment_id,
                                          f"converted at {r.applied_rate} against a reference of "
                                          f"{r.paid_ref_rate} ({(r.paid_ref_rate - r.applied_rate) / r.paid_ref_rate:.2%} "
                                          "below)", -r.markup))
    a.findings.sort(key=lambda f: (f.kind, -f.inr, f.payment_id))
    return a


def rows(a: Audit) -> list[dict]:
    return [{"finding": f.kind, "payment": f.payment_id, "inr_at_stake": f.inr, "detail": f.detail}
            for f in a.findings]
