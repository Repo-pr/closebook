"""GST refund of unutilised ITC on exports of services under LUT: the RFD-01 statements, drafted.

An exporter under a Letter of Undertaking charges no IGST, so the GST paid on its
own costs piles up as input tax credit, and can be claimed back (RFD-01,
Statement 3 for the invoices and Statement 3A for the amount, rule 89).
Closebook knows which invoices qualify for a period, because it has proven each one:

    eligible    an export invoice under an LUT in force (or signed off by the CA),
                paid in its own currency during the period, with an e-FIRA that
                matches the payment
    held back   anything short of that, with the reason (no e-FIRA, outside the
                LUT, paid in INR, not in the bank yet) so it can be fixed first
    turnover    the INR actually received in the period on eligible invoices: for
                services, the turnover of zero-rated supply is the payment received
    amount      Statement 3A, rule 89(4): turnover × Net ITC ÷ Adjusted total
                turnover. Net ITC and Adjusted total turnover come from your GST
                returns, so they are entered in data/config.json ("refund"); without
                them the statement is drafted and the amount left blank
    deadline    a claim must be filed within two years of the relevant date, for
                services the date the payment was received; rows close to it are flagged

Columns follow Statement 3: invoice number, date and value, G/S, shipping bill
and EGM (blank for services), BRC/FIRC number, date and value. The e-FIRA date
is not in the e-FIRA file Closebook reads, so the payment date stands in for it
and the row says so. A draft for the CA, not a filing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .models import Books, CloseResult, Code, money

WARN_DAYS = 90      # flag a row this close to the two-year limit


@dataclass(frozen=True)
class Row:
    invoice: str
    invoice_date: date
    client: str
    currency: str
    amount: Decimal
    inr: Decimal
    fira_no: str
    received: date
    file_by: date
    invoice_inr: Optional[Decimal] = None     # the invoice value at the reference rate on its date


@dataclass
class Refund:
    start: date
    end: date
    rows: list[Row] = field(default_factory=list)
    held: list[tuple[str, str]] = field(default_factory=list)     # (invoice, reason)
    net_itc: Optional[Decimal] = None
    adjusted_turnover: Optional[Decimal] = None

    @property
    def turnover(self) -> Decimal:
        return sum((r.inr for r in self.rows), Decimal("0"))

    @property
    def amount(self) -> Optional[Decimal]:
        if self.net_itc is None or not self.adjusted_turnover:
            return None
        return min(money(self.turnover * self.net_itc / self.adjusted_turnover), self.net_itc)

    def near_deadline(self, as_of: date) -> list[Row]:
        return [r for r in self.rows if (r.file_by - as_of).days <= WARN_DAYS]


def quarter(d: date) -> tuple[date, date]:
    q0 = (d.month - 1) // 3 * 3 + 1
    start = date(d.year, q0, 1)
    nxt = date(d.year + (q0 + 3 > 12), (q0 + 2) % 12 + 1, 1)
    return start, nxt - timedelta(days=1)


def _two_years(d: date) -> date:
    try:
        return d.replace(year=d.year + 2)
    except ValueError:              # 29 February
        return d.replace(year=d.year + 2, day=28)


def build(books: Books, res: CloseResult, start: Optional[date] = None, end: Optional[date] = None,
          config: Optional[dict] = None) -> Refund:
    if start is None or end is None:
        start, end = quarter(books.as_of)
    cfg = (config or {}).get("refund") or {}
    out = Refund(start, end)
    try:
        out.net_itc = Decimal(str(cfg["net_itc_inr"])) if cfg.get("net_itc_inr") not in (None, "") else None
        out.adjusted_turnover = (Decimal(str(cfg["adjusted_total_turnover_inr"]))
                                 if cfg.get("adjusted_total_turnover_inr") not in (None, "") else None)
    except ArithmeticError:
        out.net_itc = out.adjusted_turnover = None
    if (out.net_itc is not None and out.net_itc < 0) or (out.adjusted_turnover is not None and out.adjusted_turnover <= 0):
        out.net_itc = out.adjusted_turnover = None          # not figures a return can hold: ask again
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    fira = {f.payment_id: f for f in books.firas}
    flags: dict[str, set] = {}
    for e in res.exceptions:
        flags.setdefault(e.subject, set()).add(e.code)
    for l in sorted(res.links, key=lambda l: (pays[l.payment_id].created, l.invoice_number)):
        i, p = inv.get(l.invoice_number), pays[l.payment_id]
        if i is None or not i.is_export:
            continue
        # The relevant date is the payment's, except for an advance: the supply (the invoice) comes
        # later, and the turnover and the two-year clock run from it (s.54, Explanation 2(d)).
        relevant = max(p.created, i.issue_date)
        if not (start <= relevant <= end):
            continue
        f = flags.get(i.number, set())
        reason = ("issued outside an LUT: IGST may be due instead" if Code.LUT_NOT_IN_FORCE in f else
                  "paid in INR, not in foreign exchange" if p.currency != i.currency else
                  "no e-FIRA for the payment" if p.payment_id not in fira or Code.FIRA_MISSING in f else
                  "the e-FIRA disagrees with the payment" if Code.FIRA_MISMATCH in f else
                  "the settlement is not in the bank yet" if (Code.NOT_IN_BANK in f or Code.AWAITING_SETTLEMENT in f)
                  else "")
        if reason:
            out.held.append((i.number, reason))
            continue
        inr = money(p.amount_inr * l.amount / p.amount) if p.amount else Decimal("0")
        ref = books.ref_rates.rate(i.currency, i.issue_date) if books.ref_rates else None
        out.rows.append(Row(i.number, i.issue_date, i.client, i.currency, l.amount, inr, fira[p.payment_id].fira_no,
                            p.created, _two_years(relevant), money(i.amount * ref) if ref else None))
    return out


def statement3(r: Refund) -> list[dict]:
    return [{"Sr. No.": k, "Invoice No.": x.invoice, "Invoice Date": f"{x.invoice_date:%d-%m-%Y}",
             "Invoice Value (INR)": x.invoice_inr if x.invoice_inr is not None else x.inr,
             "Goods/Services (G/S)": "S",
             "Shipping bill/Bill of export No.": "", "Shipping bill Date": "", "Port code": "",
             "EGM Ref No.": "", "EGM Date": "", "BRC/FIRC No.": x.fira_no,
             "BRC/FIRC Date": f"{x.received:%d-%m-%Y}", "BRC/FIRC Value (INR)": x.inr,
             "closebook_note": f"{x.currency} {x.amount} from {x.client}; "
                               + ("invoice value at the reference rate on the invoice date; " if x.invoice_inr is not None
                                  else "no reference rate: invoice value shown as realised; ")
                               + f"FIRC date is the payment date; file by {x.file_by:%d %b %Y}"}
            for k, x in enumerate(r.rows, 1)]


def statement3a(r: Refund) -> dict:
    return {"Turnover of zero rated supply of goods and services": r.turnover,
            "Net input tax credit": r.net_itc if r.net_itc is not None else "",
            "Adjusted total turnover": r.adjusted_turnover if r.adjusted_turnover is not None else "",
            "Refund amount (1x2/3)": r.amount if r.amount is not None else ""}
