"""The month: what happened in it, against the month before, and whether it can be called closed.

    view        invoices issued, rupees received (matched to invoices), all money captured,
                Razorpay fees, and how many of the month's invoices are closed; each with the
                change from the previous month
    checklist   the things a CA checks before signing a month off, each computed from the books:
                Razorpay data and the bank statement reach the month end, every payment of the
                month is placed, has its e-FIRA and is in the bank, the month's invoices are
                under an LUT, nothing is past its FEMA date, the CA pack has been built
    lock        a locked month refuses new links, exception sign-offs and exclusions that touch
                its payments or invoices (including the invoices a payment settles now), and
                undoing any of those, so a closed month stays the way it was signed off.
                Unlocking is an undo, kept in the log like every other decision.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Optional

from .models import Books, CloseResult, Code


def month_of(d: date) -> str:
    return f"{d:%Y-%m}"


def bounds(m: str) -> tuple[date, date]:
    y, mo = map(int, m.split("-"))
    start = date(y, mo, 1)
    nxt = date(y + (mo == 12), mo % 12 + 1, 1)
    return start, nxt - timedelta(days=1)


def previous(m: str) -> str:
    return month_of(bounds(m)[0] - timedelta(days=1))


def months(books: Books) -> list[str]:
    ms = {month_of(i.issue_date) for i in books.invoices} | {month_of(p.created) for p in books.payments}
    return sorted(m for m in ms if m <= month_of(books.as_of))


@dataclass
class View:
    month: str
    issued: int = 0
    invoiced: dict[str, Decimal] = field(default_factory=dict)
    received_inr: Decimal = Decimal("0")
    captured_inr: Decimal = Decimal("0")
    fees_inr: Decimal = Decimal("0")
    closed: int = 0
    open_items: int = 0


def view(books: Books, res: CloseResult, m: str) -> View:
    start, end = bounds(m)
    v = View(m)
    inv_month = [i for i in books.invoices if start <= i.issue_date <= end]
    v.issued = len(inv_month)
    inv_cur: dict[str, Decimal] = defaultdict(Decimal)
    for i in inv_month:
        inv_cur[i.currency] += i.amount
    v.invoiced = dict(sorted(inv_cur.items()))
    nums = {i.number for i in inv_month}
    closed = set(res.closed)
    v.closed = len(nums & closed)
    v.open_items = len({e.subject for e in res.exceptions} & nums)
    pays = {p.payment_id: p for p in books.payments}
    seen = set()
    for l in res.links:
        p = pays[l.payment_id]
        if start <= p.created <= end and p.payment_id not in seen and p.amount:
            seen.add(p.payment_id)
            v.received_inr += (p.amount_inr * p.net / p.amount).quantize(Decimal("0.01"))
    for p in books.payments:
        if start <= p.created <= end:
            v.captured_inr += p.amount_inr
            v.fees_inr += p.fee
    return v


def change(now: Decimal, before: Decimal) -> Optional[Decimal]:
    return ((now - before) / before * 100).quantize(Decimal("0.1")) if before else None


@dataclass(frozen=True)
class Check:
    key: str
    ok: bool
    title: str
    detail: str
    where: str = ""          # a queue filter or tab to fix it


def checklist(books: Books, res: CloseResult, m: str, root: Optional[Path] = None,
              decisions: tuple = ()) -> list[Check]:
    start, end = bounds(m)
    pays = [p for p in books.payments if start <= p.created <= end]
    pay_ids = {p.payment_id for p in pays}
    month_inv = {i.number for i in books.invoices if start <= i.issue_date <= end}
    by_code: dict[Code, set] = defaultdict(set)
    for e in res.exceptions:
        by_code[e.code].add(e.subject)
    linked_inv: dict[str, set] = defaultdict(set)
    for l in res.links:
        linked_inv[l.payment_id].add(l.invoice_number)
    month_pay_inv = {n for pid in pay_ids for n in linked_inv.get(pid, ())}
    out = []

    synced_to = None
    if root is not None and (root / "razorpay" / "last_sync.json").exists():
        try:
            synced_to = date.fromisoformat(json.loads((root / "razorpay" / "last_sync.json")
                                                      .read_text(encoding="utf-8"))["to"])
        except (ValueError, KeyError):
            synced_to = None
    out.append(Check("razorpay", bool(synced_to and synced_to >= end), "Razorpay data reaches the month end",
                     f"last sync covers up to {synced_to:%d %b %Y}" if synced_to else "no sync recorded",
                     "data"))
    last_bank = max((b.credit_date for b in books.bank), default=None)
    out.append(Check("bank", bool(last_bank and last_bank >= end - timedelta(days=5)),
                     "The bank statement reaches the month end",
                     f"last credit on {last_bank:%d %b %Y}" if last_bank else "no bank statement", "data"))
    unplaced = pay_ids & (by_code[Code.UNMATCHED_PAYMENT] | by_code[Code.AMBIGUOUS_MATCH]
                          | by_code.get(Code.ON_ACCOUNT, set()) | by_code.get(Code.CURRENCY_MISMATCH, set()))
    out.append(Check("placed", not unplaced, "Every payment of the month is placed on an invoice",
                     f"{len(unplaced)} of {len(pays)} not placed" if unplaced else f"all {len(pays)} placed",
                     "calls"))
    fira_bad = month_pay_inv & (by_code[Code.FIRA_MISSING] | by_code[Code.FIRA_MISMATCH])
    out.append(Check("fira", not fira_bad, "Every international payment has a matching e-FIRA",
                     f"{len(fira_bad)} invoice(s) waiting on an e-FIRA" if fira_bad else "all matched", "money"))
    not_bank = month_pay_inv & (by_code[Code.NOT_IN_BANK] | by_code[Code.AWAITING_SETTLEMENT])
    out.append(Check("settled", not not_bank, "Every settlement of the month is in the bank",
                     f"{len(not_bank)} invoice(s) whose settlement is not in the bank" if not_bank
                     else "all found", "money"))
    lut = month_inv & by_code[Code.LUT_NOT_IN_FORCE]
    out.append(Check("lut", not lut, "The month's export invoices are under an LUT",
                     f"{len(lut)} issued outside an LUT (CA to review IGST)" if lut else "all covered", "tax"))
    # FEMA, for this month: invoices whose realisation date fell in the month and that are still unpaid,
    # unless the AD-bank letter has been marked sent or the exception signed off.
    from .rules import realisation_due
    handled = {d.subject for d in decisions if (d.kind == "sent" and d.code == "escalate")
               or (d.kind == "accept" and d.code == Code.REALISATION_OVERDUE.value)}
    fell_due = {i.number for i in books.invoices if i.is_export and i.number in by_code[Code.REALISATION_OVERDUE]
                and start <= realisation_due(i.issue_date, i.currency).due <= end}
    pending = fell_due - handled
    out.append(Check("fema", not pending, "No invoice fell past its FEMA date this month without action",
                     f"{len(pending)} fell due this month with no AD-bank letter sent" if pending
                     else (f"{len(fell_due)} fell due, all taken up with the AD bank" if fell_due else "none fell due"),
                     "deadlines"))
    built = None
    if root is not None and (root / "pack" / "summary.md").exists():
        first = (root / "pack" / "summary.md").read_text(encoding="utf-8").splitlines()[:1]
        try:
            built = date.fromisoformat(first[0].rsplit(" ", 1)[-1]) if first else None
        except ValueError:
            built = None
    # A pack built before the last change to the books is stale: the CA would get old figures.
    stale = False
    if built is not None:
        from datetime import datetime, timezone
        made = datetime.fromtimestamp((root / "pack" / "summary.md").stat().st_mtime, timezone.utc)
        for d in decisions:
            if d.kind in ("lock", "signoff", "sent", "promise", "undo") or not d.at:
                continue
            try:
                at = datetime.fromisoformat(d.at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) > made:
                stale = True
                break
    out.append(Check("pack", bool(built and built >= end and not stale), "The CA pack is built for the month",
                     ("built before the last decision: build it again" if stale
                      else f"last built as of {built:%d %b %Y}") if built else "not built yet", "pack"))
    signed = [d for d in decisions if d.kind == "signoff" and d.subject == m]
    out.append(Check("signoff", bool(signed), "The CA has signed the month off",
                     f"signed off by {signed[-1].note or 'a person'}" if signed else "not yet", ""))
    return out


def locked_months(decisions) -> set[str]:
    return {d.subject for d in decisions if d.kind == "lock"}


def touches_locked(books: Books, decisions, payment_id: str = "", invoices: tuple = (), subject: str = "",
                   res: Optional[CloseResult] = None) -> str:
    """The locked month a decision would change, or "": the payment's month, the invoices it names,
    and the invoices that payment settles now (a relink or an exclusion would reopen those)."""
    locked = locked_months(decisions)
    if not locked:
        return ""
    names = set(invoices) | ({subject} if subject else set())
    if res is not None and payment_id:
        names |= {l.invoice_number for l in res.links if l.payment_id == payment_id}
    for p in books.payments:
        if p.payment_id in (payment_id, subject) and month_of(p.created) in locked:
            return month_of(p.created)
    for i in books.invoices:
        if i.number in names and month_of(i.issue_date) in locked:
            return month_of(i.issue_date)
    return ""


def undo_touches_locked(books: Books, decisions, target, res: Optional[CloseResult] = None) -> str:
    """Withdrawing a decision changes the same things the decision did."""
    if target is None or target.kind not in ("link", "link_fx", "not_revenue", "accept"):
        return ""
    return touches_locked(books, decisions, target.payment_id, target.invoices, target.subject, res)
