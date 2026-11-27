"""Numbers for the dashboard, all computed from the close. No model, no rates invented.

Amounts stay in their invoice currency; INR appears only where Razorpay
reported it (amount_inr / base_amount) for money actually received.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from html import escape

from .models import Books, CloseResult, Code
from .rules import realisation_due

AGE_BUCKETS = ((0, 30, "0–30 days"), (31, 60, "31–60"), (61, 90, "61–90"), (91, 180, "91–180"), (181, 10**6, "180+"))


@dataclass
class ClientHealth:
    client: str
    currency: str
    invoices: int = 0
    paid: int = 0
    open_amount: Decimal = Decimal("0")
    days_to_pay: list[int] = field(default_factory=list)
    overdue: int = 0          # unpaid past the FEMA realisation date
    issues: int = 0           # exceptions on this client's invoices
    unpaid_ages: list[int] = field(default_factory=list)   # days open, invoices with no payment at all

    @property
    def late(self) -> int:
        """Unpaid invoices older than this client's own habit plus a fortnight (30 days if no habit yet)."""
        limit = (self.median_days if self.median_days is not None else 30) + 15
        return sum(1 for a in self.unpaid_ages if a > limit)

    @property
    def median_days(self):
        return int(statistics.median(self.days_to_pay)) if self.days_to_pay else None

    @property
    def status(self) -> str:
        if self.overdue:
            return "at risk"
        if self.late:
            return "paying late"
        m = self.median_days
        if m is not None and m > 45:
            return "slow payer"
        if self.open_amount and m is None:
            return "no payments yet"
        if not self.open_amount:
            return "all paid"
        return "on time"


@dataclass
class Overview:
    as_of: date
    invoices: int
    closed: int
    in_queue: int
    close_rate: float
    outstanding: dict[str, Decimal]
    ageing: dict[str, dict[str, Decimal]]            # currency -> bucket -> amount
    received_inr: Decimal
    fees_inr: Decimal
    gst_on_fees_inr: Decimal
    receipts_by_month: list[tuple[str, Decimal]]       # ("2026-03", INR)
    deadlines: list[tuple[date, str, str, Decimal, int]]  # due, invoice, client/currency, open, days left
    queue_by_code: dict[str, int]
    clients: list[ClientHealth]


def open_amounts(books: Books, res: CloseResult) -> dict[str, Decimal]:
    got: dict[str, Decimal] = defaultdict(Decimal)
    for l in res.links:
        got[l.invoice_number] += l.amount
    return {i.number: i.amount - got[i.number] for i in books.invoices if i.amount - got[i.number] > 0}


def overview(books: Books, res: CloseResult) -> Overview:
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    opened = open_amounts(books, res)
    outstanding: dict[str, Decimal] = defaultdict(Decimal)
    ageing: dict[str, dict[str, Decimal]] = defaultdict(lambda: {b[2]: Decimal("0") for b in AGE_BUCKETS})
    for n, amt in opened.items():
        i = inv[n]
        outstanding[i.currency] += amt
        age = max(0, (books.as_of - i.issue_date).days)     # an invoice dated ahead counts as new
        label = next(b[2] for b in AGE_BUCKETS if b[0] <= age <= b[1])
        ageing[i.currency][label] += amt

    received_inr = Decimal("0")
    by_month: dict[str, Decimal] = defaultdict(Decimal)
    seen = set()
    for l in res.links:
        p = pays[l.payment_id]
        if p.payment_id in seen or not p.amount:
            continue
        seen.add(p.payment_id)
        inr = (p.amount_inr * p.net / p.amount).quantize(Decimal("0.01"))
        received_inr += inr
        by_month[f"{p.created:%Y-%m}"] += inr

    deadlines = []
    for n, amt in opened.items():
        i = inv[n]
        if not i.is_export:
            continue
        due = realisation_due(i.issue_date, i.currency).due
        left = (due - books.as_of).days
        if left <= 90:
            deadlines.append((due, n, f"{i.client} · {i.currency}", amt, left))
    deadlines.sort()

    q: dict[str, int] = defaultdict(int)
    for e in res.exceptions:
        q[e.code.value] += 1
    in_queue = len({e.subject for e in res.exceptions} & set(inv))

    clients: dict[tuple[str, str], ClientHealth] = {}
    flagged = defaultdict(int)
    for e in res.exceptions:
        if e.subject in inv:
            flagged[e.subject] += 1
    first_pay: dict[str, date] = {}
    for l in res.links:
        d = pays[l.payment_id].created
        first_pay[l.invoice_number] = min(first_pay.get(l.invoice_number, d), d)
    overdue_inv = {e.subject for e in res.exceptions if e.code == Code.REALISATION_OVERDUE}
    under_review = {e.subject for e in res.exceptions if e.code == Code.NEEDS_REVIEW}
    for i in books.invoices:
        c = clients.setdefault((i.client, i.currency), ClientHealth(i.client, i.currency))
        c.invoices += 1
        c.issues += flagged.get(i.number, 0)
        if i.number in opened:
            c.open_amount += opened[i.number]
        if i.number in first_pay:
            c.paid += 1
            c.days_to_pay.append((first_pay[i.number] - i.issue_date).days)
        elif i.number in opened and i.number not in under_review:   # may already be paid: not "late" yet
            c.unpaid_ages.append((books.as_of - i.issue_date).days)
        if i.number in overdue_inv:
            c.overdue += 1
    order = {"at risk": 0, "paying late": 1, "slow payer": 2, "no payments yet": 3, "on time": 4, "all paid": 5}
    cl = sorted(clients.values(), key=lambda c: (order[c.status], -c.open_amount))

    return Overview(books.as_of, len(books.invoices), len(res.closed), in_queue,
                    len(res.closed) / len(books.invoices) if books.invoices else 0.0,
                    dict(sorted(outstanding.items())), dict(ageing), received_inr,
                    sum((p.fee for p in books.payments), Decimal("0")),
                    sum((p.tax for p in books.payments), Decimal("0")),
                    sorted(by_month.items()), deadlines, dict(q), cl)


# --- SVG, drawn on the server: no script, no external library -----------------

def _fmt(x: Decimal) -> str:
    x = float(x)
    for unit, div in (("Cr", 1e7), ("L", 1e5), ("k", 1e3)):
        if abs(x) >= div:
            return f"{x / div:.1f}{unit}"
    return f"{x:,.0f}"


def svg_columns(series: list[tuple[str, Decimal]], width=560, height=180, colour="#2f6fdf") -> str:
    if not series:
        return '<p class="muted">No receipts yet.</p>'
    top = max(float(v) for _, v in series) or 1.0
    n = len(series)
    gap, pad_b, pad_t = 8, 22, 16
    bw = (width - gap * (n + 1)) / n
    bars = []
    for k, (label, v) in enumerate(series):
        label = escape(str(label))
        h = (height - pad_b - pad_t) * float(v) / top
        x = gap + k * (bw + gap)
        y = height - pad_b - h
        bars.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{h:.1f}" rx="3" fill="{colour}">'
                    f'<title>{label}: INR {float(v):,.2f}</title></rect>'
                    f'<text x="{x + bw / 2:.1f}" y="{y - 4:.1f}" text-anchor="middle" class="sv">{_fmt(v)}</text>'
                    f'<text x="{x + bw / 2:.1f}" y="{height - 6}" text-anchor="middle" class="sl">{label[2:]}</text>')
    return (f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" aria-label="Receipts by month">'
            + "".join(bars) + "</svg>")


def svg_stacked(rows: dict[str, dict[str, Decimal]], width=560) -> str:
    """One bar per currency, split into age buckets (each bar to its own scale)."""
    if not rows:
        return '<p class="muted">Nothing outstanding.</p>'
    colours = ["#7fb3ff", "#4f8fe8", "#f0b44c", "#e8793b", "#c8382f"]
    row_h, label_w = 30, 60
    out = []
    for k, (cur, buckets) in enumerate(sorted(rows.items())):
        cur = escape(str(cur))
        total = float(sum(buckets.values())) or 1.0
        x, y = label_w, 8 + k * row_h
        out.append(f'<text x="0" y="{y + 15}" class="sl" text-anchor="start">{cur}</text>')
        for c, (label, v) in zip(colours, buckets.items()):
            w = (width - label_w - 70) * float(v) / total
            if w > 0:
                out.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="20" fill="{c}">'
                           f'<title>{cur} {label}: {float(v):,.2f}</title></rect>')
            x += w
        out.append(f'<text x="{x + 6:.1f}" y="{y + 15}" class="sv" text-anchor="start">{_fmt(Decimal(total))}</text>')
    h = 16 + len(rows) * row_h + 18
    legend = "".join(f'<rect x="{label_w + k * 92}" y="{h - 14}" width="10" height="10" fill="{c}"/>'
                     f'<text x="{label_w + k * 92 + 14}" y="{h - 5}" class="sl" text-anchor="start">{b[2]}</text>'
                     for k, (c, b) in enumerate(zip(colours, AGE_BUCKETS)))
    return f'<svg viewBox="0 0 {width} {h}" class="chart" role="img" aria-label="Outstanding by age">{"".join(out)}{legend}</svg>'


def svg_donut(closed: int, total: int, size=120) -> str:
    import math
    frac = closed / total if total else 0
    r, c = 46, size / 2
    end = 2 * math.pi * frac - math.pi / 2
    large = 1 if frac > 0.5 else 0
    x, y = c + r * math.cos(end), c + r * math.sin(end)
    arc = (f'<path d="M {c} {c - r} A {r} {r} 0 {large} 1 {x:.2f} {y:.2f}" stroke="#0b6b3a" stroke-width="14" fill="none"/>'
           if 0 < frac < 1 else
           (f'<circle cx="{c}" cy="{c}" r="{r}" stroke="#0b6b3a" stroke-width="14" fill="none"/>' if frac >= 1 else ""))
    return (f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" role="img" aria-label="Close rate">'
            f'<circle cx="{c}" cy="{c}" r="{r}" stroke="#e3e7ec" stroke-width="14" fill="none"/>{arc}'
            f'<text x="{c}" y="{c + 6}" text-anchor="middle" font-size="20" font-weight="700">{frac:.0%}</text></svg>')


def svg_hbars(series: list[tuple], width=560, colour="#0b6b3a", aria="Cash expected") -> str:
    """Horizontal bars with full labels, one scale. Rows are (label, value) or (label, value, colour)."""
    if not series or not any(r[1] for r in series):
        return '<p class="muted">Nothing is expected on a date yet.</p>'
    top = max(float(r[1]) for r in series) or 1.0
    row_h, label_w, value_w = 30, 120, 80
    out = []
    for k, row in enumerate(series):
        label, v = escape(str(row[0])), row[1]
        fill = row[2] if len(row) > 2 else colour
        y = 6 + k * row_h
        w = (width - label_w - value_w) * float(v) / top
        out.append(f'<text x="0" y="{y + 15}" class="sl" text-anchor="start">{label}</text>'
                   f'<rect x="{label_w}" y="{y + 2}" width="{width - label_w - value_w}" height="18" rx="4" fill="#eef1f5"/>'
                   + (f'<rect x="{label_w}" y="{y + 2}" width="{w:.1f}" height="18" rx="4" fill="{fill}">'
                      f'<title>{label}: INR {float(v):,.2f}</title></rect>' if w > 0 else "")
                   + f'<text x="{width}" y="{y + 15}" class="sv" text-anchor="end">₹{_fmt(v)}</text>')
    h = 12 + len(series) * row_h
    return f'<svg viewBox="0 0 {width} {h}" class="chart" role="img" aria-label="{aria}">{"".join(out)}</svg>'
