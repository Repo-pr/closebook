"""Ask your books: a question in plain English (or Hinglish), answered from the close.

Understanding and answering are split, so no model can state a wrong figure:

    understand   pick one of a fixed set of questions Closebook can compute,
                 plus its argument (a client or an invoice that exists).
                 A model does this when a key is set; otherwise a keyword router.
                 A model reply that names no known tool or an unknown argument is
                 discarded and the router is used.
    compute      the tool runs over the close: every figure is code's.
    answer       a template turns the result into sentences, with a table.

The month note on the dashboard is built the same way: computed facts in a
template; a model may rewrite its wording only behind the number guard.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Optional

from .analytics import Overview, open_amounts, overview
from .draft import Ledger, check, render
from .models import Books, CloseResult, Code, fmt, group_in
from .reconcile import norm

TOOLS = {
    "outstanding": "how much is still owed, by currency, optionally for one client",
    "deadlines": "FEMA realisation deadlines: overdue and due in the next 90 days",
    "client": "one client's invoices, payments, payment habit and open amount",
    "invoice": "where one invoice stands: payments, match, exceptions",
    "fees": "Razorpay fees and the GST on them",
    "received": "money received in INR, by month",
    "queue": "what needs attention: the exceptions queue by type",
    "forecast": "cash expected in over the next 30, 60 and 90 days, from each client's payment habit",
    "late": "clients paying late: unpaid invoices past each client's own habit, and days to collect",
    "fira": "e-FIRA status: payments with no e-FIRA or a mismatched one",
    "fx": "foreign-exchange gain or loss on realised invoices, and receivables in INR at today's reference rate",
    "audit": "Razorpay audit: fees above the agreed rate, FX markup, late settlements",
    "refund": "the GST refund of ITC on exports under LUT for this quarter",
    "collect": "collections: which clients to chase today, at which stage",
    "stuck": "invoices that cannot close yet, grouped by what is holding each one, with the money involved",
    "close": "one month's close: figures, checklist, lock and CA sign-off (arg: month as YYYY-MM)",
    "help": "the question is about something Closebook cannot compute",
}
EXAMPLES = ["How much does Acme owe us?", "Which FEMA deadlines are coming up?", "Where is CB-2607-0050?",
            "How much did we pay Razorpay in fees?", "How much came in each month?", "What needs my attention?",
            "Kestrel ka kitna baki hai?", "How much cash do we expect next month?"]

# Questions about things Closebook does not compute: answered as such, never guessed at.
OUT_OF_SCOPE = re.compile(r"\b(tds|tcs|income ?tax|advance tax|gst (payable|liability|return due)|gstr-?3b|"
                          r"salary|salaries|payroll|pf|esi|profit|p&l|balance sheet|depreciation|expenses?)\b")
_MONTHS = {m: n for n, ms in enumerate([("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
                                        ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
                                        ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
                                        ("dec", "december")], 1) for m in ms}


def _find_month(q: str, books: Books) -> str:
    """A month the question names (YYYY-MM, a month name, "this month", "last month"), as YYYY-MM, or ""."""
    ql = q.lower()
    m = re.search(r"\b(20\d\d)-(0[1-9]|1[0-2])\b", ql)
    if m:
        return m.group()
    y, mo = books.as_of.year, books.as_of.month
    if re.search(r"\b(this month|is mahine|iss mahine)\b", ql):
        return f"{y}-{mo:02d}"
    if re.search(r"\b(last month|previous month|pichle mahine|pichhle mahine)\b", ql):
        return f"{y - (mo == 1)}-{(mo - 2) % 12 + 1:02d}"
    for w in re.findall(r"[a-z]+", ql):
        n = _MONTHS.get(w)
        if n and not (w == "may" and not re.search(r"\bmay\s+(20\d\d|month|close|ka|ki|mein|me)\b|\bin may\b", ql)):
            yr = re.search(r"\b(20\d\d)\b", ql)
            year = int(yr.group()) if yr else (y if n <= mo else y - 1)   # the latest such month to date
            return f"{year}-{n:02d}"
    return ""


_KEYWORDS = [
    ("stuck", r"\b(stuck|fas\w*|phas\w*|atak\w*|atk\w*|blocked invoices?|can'?t close|cannot close|"
              r"not closed|why (is|are) .* open|open items?)\b"),
    ("close", r"\b(lock\w*|sign ?off|signed off|checklist|month close|close the month|close status|"
              r"closing)\b"),
    ("fees", r"\b(fee|fees|charge|charges|commission|mdr|razorpay (cut|charges))\b"),
    ("refund", r"\b(gst refund|refund of itc|itc refund|rfd|refund claim|statement 3)\b|"
               r"\brefund\b.*\b(gst|itc|lut|kitna|milega)\b|\b(gst|itc)\b.*\brefund\b"),
    ("audit", r"\b(audit|overcharg\w*|markup|mark-up|settlement delay|late settlement\w*)\b"),
    ("fx", r"\b(fx|forex|exchange|currency (gain|loss)|gain|loss|lose|lost)\b"),
    ("collect", r"\b(chase|collections?|remind\w*|follow ?up|whom to call|kisko)\b"),
    ("fira", r"\b((e-?)?firas?|firc|brc|proof of export)\b"),
    ("deadlines", r"\b(deadline|deadlines|fema|realis\w*|realiz\w*|due date|rbi)\b"),
    ("late", r"\b(late|overdue|delay\w*|der|dso|days to (pay|collect)|slow|kaun|who pays|habit)\b"),
    ("forecast", r"\b(expect|expected|expecting|forecast|projection|projected|cash ?flow|next month|coming in|"
                 r"will (we )?(get|receive)|aayega|aane wala|aane wali|milega|kab)\b"),
    ("received", r"\b(received|collected|came in|inflow|receipts|revenue|mila|aaya)\b"),
    ("outstanding", r"\b(owe|owes|owed|outstanding|unpaid|pending|receivable|receivables|baki|baaki|bakaya|due|"
                    r"aana)\b"),
    ("queue", r"\b(queue|exception|exceptions|problem|problems|issue|issues|attention|todo|to do|fix)\b"),
]

GENERIC = {"the", "and", "of", "co", "company", "inc", "ltd", "limited", "llc", "pvt", "private", "corp",
           "corporation", "gmbh", "bv", "pty", "plc", "sa", "ag", "studio", "group", "global", "labs",
           "trading", "exports", "services", "solutions", "india"}
INVOICE_LIKE = re.compile(r"\b[A-Za-z]{1,6}[-/]?\d{2,}[-/]\d{2,}\b")


@dataclass
class Answer:
    tool: str
    arg: str
    text: str
    rows: list[dict] = field(default_factory=list)
    understood_by: str = "keywords"
    note: str = ""


def _m(cur, x) -> str:
    return fmt(cur, x)


def _find_invoice(q: str, books: Books) -> Optional[str]:
    nums = {i.number.upper(): i.number for i in books.invoices}
    for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9/_-]{3,}", q):
        if tok.upper() in nums:
            return nums[tok.upper()]
    return None


def _find_client(q: str, books: Books) -> Optional[str]:
    """The client the question names, by its distinctive words; the full name wins over a part,
    and a tie between two clients is not guessed."""
    words = set(norm(q).split())
    scored = []
    for c in sorted({i.client for i in books.invoices}):
        parts = norm(c).split()
        distinct = [w for w in parts if w not in GENERIC and len(w) >= 3] or [w for w in parts if len(w) >= 3]
        hits = sum(1 for w in distinct if w in words)
        if hits:
            scored.append((hits == len(distinct), hits, sum(1 for w in parts if w in words), c))
    if not scored:
        return None
    scored.sort(reverse=True)
    if len(scored) > 1 and scored[0][:3] == scored[1][:3]:
        return None
    return scored[0][3]


def route(q: str, books: Books) -> tuple[str, str]:
    inv = _find_invoice(q, books)
    if inv:
        return "invoice", inv
    looks = INVOICE_LIKE.search(q)
    if looks:
        return "invoice", looks.group()
    client = _find_client(q, books)
    ql = q.lower()
    if OUT_OF_SCOPE.search(ql):
        return "help", "out of scope"
    month = _find_month(q, books)
    for tool, pat in _KEYWORDS:
        if re.search(pat, ql):
            if tool == "outstanding" and client:
                return "client", client
            if tool == "close":
                return tool, month
            return tool, client or ""
    if client:
        return "client", client
    if month:
        return "close", month
    return "help", ""


Chooser = Callable[[str, str], str]


def model_route(q: str, books: Books, call: Chooser) -> Optional[tuple[str, str]]:
    clients = sorted({i.client for i in books.invoices})
    system = ("You map a user's question about their export books to exactly one tool. Reply with JSON only: "
              '{"tool": "<name>", "arg": "<client name, invoice number, or empty>"}. Never answer the question.')
    user = (f"Tools:\n" + "\n".join(f"- {k}: {v}" for k, v in TOOLS.items())
            + f"\nKnown clients: {', '.join(clients)}\nQuestion: {q}")
    try:
        raw = call(system, user)
        m = re.search(r"\{.*\}", raw, re.S)
        d = json.loads(m.group()) if m else {}
    except Exception:  # noqa: BLE001 - any failure falls back to the router
        return None
    tool, arg = str(d.get("tool", "")), str(d.get("arg", "") or "").strip()
    if tool not in TOOLS:
        return None
    by_upper = {i.number.upper(): i.number for i in books.invoices}
    by_norm = {norm(c): c for c in clients}
    if tool == "invoice":
        arg = by_upper.get(arg.upper(), "")
        if not arg:
            return None
    elif tool == "close":
        arg = _find_month(arg, books) or _find_month(q, books)
    elif tool == "help":
        arg = ""
    elif arg:
        arg = by_norm.get(norm(arg), "")
        if not arg and tool == "client":
            return None
    return tool, arg


def answer(q: str, books: Books, res: CloseResult, chooser: Optional[Chooser] = None) -> Answer:
    picked = model_route(q, books, chooser) if chooser else None
    by = "model" if picked else "keywords"
    tool, arg = picked or route(q, books)
    a = TOOL_FUNCS[tool](books, res, arg)
    a.understood_by = by
    return a


# --- the tools -------------------------------------------------------------------

def t_outstanding(books, res, client=""):
    inv = {i.number: i for i in books.invoices}
    opened = open_amounts(books, res)
    rows, tot = [], {}
    for n, amt in sorted(opened.items(), key=lambda kv: inv[kv[0]].issue_date):
        i = inv[n]
        if client and i.client != client:
            continue
        tot[i.currency] = tot.get(i.currency, Decimal("0")) + amt
        rows.append({"Invoice": n, "Client": i.client, "Issued": f"{i.issue_date:%d %b %Y}",
                     "Open": _m(i.currency, amt), "Age (days)": (books.as_of - i.issue_date).days})
    who = f"{client} owes" if client else "Clients owe"
    if not tot:
        return Answer("outstanding", client, f"{who.replace('owes', 'owes nothing').replace('Clients owe', 'Nothing is outstanding')}.")
    totals = ", ".join(_m(c, v) for c, v in sorted(tot.items()))
    return Answer("outstanding", client, f"{who} {totals} across {len(rows)} open invoice(s), oldest first below.", rows)


def t_deadlines(books, res, _=""):
    ov = overview(books, res)
    rows = [{"Due": f"{d:%d %b %Y}", "Invoice": n, "Client": who, "Open": fmt(who.rsplit(" · ", 1)[-1], amt),
             "Status": f"{-left} days overdue" if left < 0 else f"{left} days left"}
            for d, n, who, amt, left in ov.deadlines]
    over = sum(1 for r in ov.deadlines if r[4] < 0)
    if not rows:
        return Answer("deadlines", "", "No FEMA realisation deadline is overdue or due in the next 90 days.")
    return Answer("deadlines", "", f"{over} invoice(s) are past their FEMA realisation date and "
                  f"{len(rows) - over} fall due within 90 days. An AD bank can extend the period on request.", rows,
                  note="Dates from the dated FEMA table read on 5 November 2026.")


def t_client(books, res, client=""):
    if not client:
        return t_outstanding(books, res, "")
    ov = overview(books, res)
    hs = [c for c in ov.clients if c.client == client]
    rows = []
    links = {}
    for l in res.links:
        links.setdefault(l.invoice_number, []).append(l)
    flagged = {}
    for e in res.exceptions:
        flagged.setdefault(e.subject, []).append(e.code.value)
    for i in sorted((i for i in books.invoices if i.client == client), key=lambda i: i.issue_date):
        rows.append({"Invoice": i.number, "Issued": f"{i.issue_date:%d %b %Y}", "Amount": _m(i.currency, i.amount),
                     "Paid by": ", ".join(l.payment_id for l in links.get(i.number, [])) or "—",
                     "Status": "closed" if i.number in res.closed else ", ".join(flagged.get(i.number, [])) or "open"})
    parts = []
    for h in hs:
        habit = f"usually pays {h.median_days} days after the invoice" if h.median_days is not None else "has no matched payments yet"
        parts.append(f"{h.invoices} invoice(s) in {h.currency}, {h.paid} paid, {_m(h.currency, h.open_amount)} open; "
                     f"{habit}. Status: {h.status}.")
    return Answer("client", client, f"{client}: " + " ".join(parts), rows)


def t_invoice(books, res, number=""):
    i = next((x for x in books.invoices if x.number == number), None)
    if i is None:
        return Answer("invoice", number, f"No invoice {number} in the books.")
    ls = [l for l in res.links if l.invoice_number == number]
    ex = [e for e in res.exceptions if e.subject == number]
    rows = [{"Payment": l.payment_id, "Amount": _m(i.currency, l.amount), "Match": l.method.value,
             "Evidence": "; ".join(l.evidence)} for l in ls]
    state = "closed: invoice, payment, e-FIRA and bank all agree" if number in res.closed else \
        "open: " + "; ".join(f"{e.code.value} ({e.detail})" for e in ex)
    return Answer("invoice", number, f"{number} to {i.client}, {_m(i.currency, i.amount)}, issued "
                  f"{i.issue_date:%d %b %Y}, is {state}.", rows)


def _client_payments(books, res, client):
    """Payments matched to this client's invoices (all payments if no client)."""
    if not client:
        return list(books.payments)
    mine = {i.number for i in books.invoices if i.client == client}
    ids = {l.payment_id for l in res.links if l.invoice_number in mine}
    return [p for p in books.payments if p.payment_id in ids]


def _for(client):
    return f" for {client}" if client else ""


def t_fees(books, res, client=""):
    pays = _client_payments(books, res, client)
    fee = sum((p.fee for p in pays), Decimal("0"))
    gst = sum((p.tax for p in pays), Decimal("0"))
    gross = sum((p.amount_inr for p in pays), Decimal("0"))
    pct = f"{fee / gross * 100:.2f}%" if gross else "n/a"
    rows = [{"Payment": p.payment_id, "Date": f"{p.created:%d %b %Y}", "Gross INR": group_in(p.amount_inr),
             "Fee incl. GST": group_in(p.fee), "GST": group_in(p.tax)}
            for p in sorted(pays, key=lambda p: -p.fee)[:15]]
    scope = (f"on INR {group_in(gross)} of {client}'s matched payments" if client else
             f"on INR {group_in(gross)} captured (every payment, matched to an invoice or not)")
    return Answer("fees", client, f"Razorpay charged INR {group_in(fee)}, including INR {group_in(gst)} GST, {scope}: "
                  f"{pct} all-in. The GST may be claimable as input tax credit; your CA confirms.", rows,
                  note="Largest fees first. Razorpay's fee field already includes the GST.")


def t_received(books, res, client=""):
    if not client:
        ov = overview(books, res)
        rows = [{"Month": m, "Received (INR)": group_in(v)} for m, v in ov.receipts_by_month]
        return Answer("received", "", f"INR {group_in(ov.received_inr)} received and matched to invoices, by month "
                      "below. Fees are on every captured payment, matched or not, so their base is larger.", rows)
    by_month: dict[str, Decimal] = {}
    for p in _client_payments(books, res, client):
        if p.amount:
            by_month[f"{p.created:%Y-%m}"] = by_month.get(f"{p.created:%Y-%m}", Decimal("0")) + \
                (p.amount_inr * p.net / p.amount).quantize(Decimal("0.01"))
    total = sum(by_month.values(), Decimal("0"))
    rows = [{"Month": m, "Received (INR)": group_in(v)} for m, v in sorted(by_month.items())]
    return Answer("received", client, f"INR {group_in(total)} received from {client} and matched to its invoices.", rows)


def t_queue(books, res, _=""):
    from .reconcile import ACTIONS
    q: dict[Code, int] = {}
    for e in res.exceptions:
        q[e.code] = q.get(e.code, 0) + 1
    rows = [{"Type": c.value, "Count": n, "What to do": ACTIONS[c]} for c, n in sorted(q.items(), key=lambda x: -x[1])]
    return Answer("queue", "", f"{len(res.closed)} of {len(books.invoices)} invoices are closed. "
                  f"{sum(q.values())} item(s) need attention, by type below.", rows)


def t_forecast(books, res, client=""):
    from .forecast import BLOCKED, BUCKETS, LATE, forecast
    fc = forecast(books, res)
    if client:
        fc.items = [e for e in fc.items if e.client == client]
        fc.left_out = [n for n in fc.left_out if any(i.number == n and i.client == client for i in books.invoices)]
    raw, wtd = fc.by_bucket(), fc.by_bucket(weighted=True)
    rows = []
    for label in [b[2] for b in BUCKETS] + [LATE, BLOCKED]:
        if not raw[label]:
            continue
        inr, missing = fc.inr(wtd[label])
        rows.append({"When": label, "Open": ", ".join(_m(c, v) for c, v in sorted(raw[label].items())),
                     "Expected, INR": ("—" if label in (LATE, BLOCKED) else
                                       f"INR {group_in(inr)}" + (f" + {', '.join(missing)} (no rate yet)" if missing else "")),
                     "Invoices": sum(1 for e in fc.items if e.bucket == label)})
    soon, missing = fc.inr(wtd[BUCKETS[0][2]])
    text = (f"About INR {group_in(soon)} is expected{_for(client)} in the next 30 days, from each client's own "
            "payment habit and record, at the latest rates Razorpay applied.")
    if missing:
        text += (f" Not counted: {', '.join(_m(c, v) for c, v in sorted(raw[BUCKETS[0][2]].items()) if c in missing)}"
                 ", because Razorpay has applied no rate for it yet.")
    late = sum(1 for e in fc.items if e.bucket == LATE)
    if late:
        text += f" {late} invoice(s) are well past their client's habit and get no date."
    if fc.left_out:
        text += f" {len(fc.left_out)} invoice(s) are left out because a payment may already cover them."
    rate_note = ", ".join(f"{c} {r}" for c, r in sorted(fc.rates.items())) or "none yet"
    return Answer("forecast", client, text, rows,
                  note=f"An estimate, not a promise. Rates used: {rate_note}. Backtested in the scorecard.")


def t_deadlines_for(books, res, client=""):
    a = t_deadlines(books, res)
    if client:
        a.rows = [r for r in a.rows if r["Client"].startswith(client + " · ")]
        a.arg = client
        a.text = (f"{client}: {len(a.rows)} invoice(s) overdue or due within 90 days for FEMA realisation."
                  if a.rows else f"{client} has no FEMA realisation deadline overdue or due in the next 90 days.")
    return a


def t_late(books, res, client=""):
    ov = overview(books, res)
    hs = [c for c in ov.clients if (not client or c.client == client)]
    rows = [{"Client": c.client, "Currency": c.currency, "Usually pays in": "—" if c.median_days is None
             else f"{c.median_days} days", "Late invoices": c.late, "Open": _m(c.currency, c.open_amount),
             "Status": c.status} for c in hs if c.late or c.status in ("at risk", "slow payer") or client]
    days = [d for c in ov.clients for d in c.days_to_pay]
    import statistics
    typical = f"{statistics.median(days):.0f} days" if days else "unknown"
    if client:
        text = f"{client}: " + (rows[0]["Status"] + ", usually pays in " + rows[0]["Usually pays in"]
                                if rows else "no invoices") + "."
    else:
        text = (f"{len(rows)} client(s) are paying late or slowly. Across all clients, an invoice is usually paid "
                f"{typical} after it is issued (median, matched payments).")
    return Answer("late", client, text, rows,
                  note="Late: unpaid past the client's own habit plus a fortnight. At risk: past the FEMA date.")


def t_fira(books, res, client=""):
    inv = {i.number: i for i in books.invoices}
    ex = [e for e in res.exceptions if e.code in (Code.FIRA_MISSING, Code.FIRA_MISMATCH)
          and (not client or inv.get(e.subject) and inv[e.subject].client == client)]
    rows = [{"Invoice": e.subject, "Client": inv[e.subject].client if e.subject in inv else "", "Problem": e.code.value,
             "Detail": e.detail} for e in ex]
    missing = sum(1 for e in ex if e.code == Code.FIRA_MISSING)
    text = (f"{missing} payment(s){_for(client)} have no e-FIRA and {len(ex) - missing} have one that disagrees "
            "with the payment. Razorpay support issues and corrects them; the queue has a drafted request."
            if ex else f"Every international payment{_for(client)} has a matching e-FIRA.")
    return Answer("fira", client, text, rows)


def t_help(books, res, why=""):
    rows = [{"Ask about": k, "For example": v} for k, v in [
        ("what is owed", "How much does Acme owe?  ·  kitna baki hai?"),
        ("cash expected", "How much cash do we expect next month?  ·  paisa kab aayega?"),
        ("late payers", "Who pays late?  ·  kaun late hai?"),
        ("one invoice", "Where is CB-2601-0001?"),
        ("FEMA deadlines", "Which FEMA deadlines are coming up?"),
        ("e-FIRAs", "Which e-FIRAs are missing?"),
        ("fees, receipts", "How much did we pay Razorpay in fees?  ·  How much came in each month?"),
        ("FX, in rupees", "How much did we lose on exchange?  ·  Acme fx loss"),
        ("Razorpay audit", "Did Razorpay overcharge us?"),
        ("GST refund", "GST refund kitna milega?"),
        ("collections", "Whom to chase today?"),
        ("stuck invoices", "Which invoices are stuck?  ·  kitne paise fase hai?"),
        ("a month's close", "Is November locked?  ·  October checklist"),
        ("the queue", "What needs my attention?")]]
    if why == "out of scope":
        return Answer("help", "", "Closebook does not compute that: it closes export receivables (invoices, Razorpay "
                      "payments, e-FIRAs, the bank) and the checks around them. Tax payable, TDS, payroll and profit "
                      "are for your accounts or your CA. These are the questions it answers from the books:", rows)
    return Answer("help", "", "Closebook could not tell which of its questions this is, so it did not guess. "
                  "These are the questions it answers from the books:", rows)


def t_fx(books, res, client=""):
    from .fx import quarter_report
    r = quarter_report(books, res)
    if not r.realised and not r.open:
        return Answer("fx", "", "No reference rates yet: add a rates file (RBI / FBIL reference rates) on the Data "
                      "tab, and Closebook will value FX gain or loss and receivables in rupees.")
    if client:
        r.realised = [x for x in r.realised if x.client == client]
        r.open = [x for x in r.open if x.client == client]
    rows = [{"Invoice": x.invoice, "Client": x.client, "Amount": _m(x.currency, x.amount),
             "Booked → got": f"{x.booked_rate} → {x.applied_rate}", "Gain/loss INR": group_in(x.gain)}
            for x in sorted(r.realised, key=lambda x: x.gain)][:20]
    sign = "gain" if r.gain >= 0 else "loss"
    return Answer("fx", client, f"Invoices realised {r.period[0]:%d %b} to {r.period[1]:%d %b %Y}{_for(client)} show an "
                  f"exchange {sign} of INR {group_in(abs(r.gain))} against the "
                  f"reference rate on each invoice date: INR {group_in(r.total('market'))} from the currency moving, "
                  f"INR {group_in(r.total('markup'))} from Razorpay's conversion. What is still owed is worth INR "
                  f"{group_in(r.receivable_inr)} at today's reference rate.", rows,
                  note=f"Reference rates: {r.source or 'none'}. Booking basis: the reference rate on the invoice date.")


def t_audit(books, res, _=""):
    from .audit import run
    a = run(books, res, books.config.get("razorpay_contract"))
    rows = [{"Finding": f.kind.replace("_", " "), "Payment": f.payment_id,
             "At stake INR": group_in(f.inr) if f.inr else "—", "Detail": f.detail} for f in a.findings[:30]]
    over = a.total("overcharge") + a.total("above_usual")
    return Answer("audit", "", f"{len(a.findings)} finding(s): INR {group_in(over)} in fees above the expected rate "
                  f"(with GST), {a.count('late_settlement')} late settlement(s)"
                  + (f", and an average FX markup of {a.fx_markup_pct}% against the reference rate" if a.fx_markup_pct
                     is not None else "") + ".", rows)


def t_refund(books, res, _=""):
    from .refund import build
    r = build(books, res, config=books.config)
    amt = f"INR {group_in(r.amount)}" if r.amount is not None else "not computed (enter Net ITC and Adjusted total turnover)"
    rows = [{"Invoice": x.invoice, "Client": x.client, "INR realised": group_in(x.inr), "FIRC": x.fira_no,
             "File by": f"{x.file_by:%d %b %Y}"} for x in r.rows[:30]]
    return Answer("refund", "", f"{r.start:%d %b %Y} to {r.end:%d %b %Y}: {len(r.rows)} eligible invoice(s), "
                  f"turnover of zero-rated supply INR {group_in(r.turnover)}; refund {amt}. {len(r.held)} held back.",
                  rows, note="A draft for your CA (RFD-01 Statements 3 and 3A), not a filing.")


def t_collect(books, res, client=""):
    from .collect import schedule
    items = [x for x in schedule(books, res, books.log) if not client or x.client == client]
    today = [x for x in items if x.action_on <= books.as_of]
    rows = [{"Invoice": x.invoice, "Client": x.client, "Open": _m(x.currency, x.open), "Stage": x.stage,
             "Next": x.action} for x in today[:30]]
    return Answer("collect", client, f"{len(today)} collection action(s) are due today{_for(client)}, "
                  f"{sum(1 for x in today if x.stage == 'escalate')} of them FEMA escalations.", rows)


_WHY = {Code.REALISATION_OVERDUE: "past the FEMA realisation date", Code.UNPAID: "not paid yet",
        Code.PARTIAL_PAYMENT: "paid in part", Code.OVERPAID: "paid more than invoiced",
        Code.FIRA_MISSING: "paid, no e-FIRA yet", Code.FIRA_MISMATCH: "e-FIRA does not match the payment",
        Code.NOT_IN_BANK: "settlement not seen in the bank", Code.LUT_NOT_IN_FORCE: "no LUT in force on the date",
        Code.PAYMENT_BLOCKED: "client tried to pay, Razorpay refused", Code.AWAITING_SETTLEMENT:
        "paid, Razorpay has not settled yet", Code.NEEDS_REVIEW: "an ambiguous payment may settle it: your call"}
_ORDER = [Code.REALISATION_OVERDUE, Code.PAYMENT_BLOCKED, Code.LUT_NOT_IN_FORCE, Code.NEEDS_REVIEW,
          Code.FIRA_MISMATCH, Code.FIRA_MISSING, Code.NOT_IN_BANK, Code.PARTIAL_PAYMENT, Code.OVERPAID,
          Code.AWAITING_SETTLEMENT, Code.UNPAID]


def t_stuck(books, res, client=""):
    """Every invoice that is not closed, under the one reason that matters most for it."""
    from .reconcile import ACTIONS
    codes: dict[str, set] = {}
    for e in res.exceptions:
        codes.setdefault(e.subject, set()).add(e.code)
    opened = open_amounts(books, res)
    groups: dict[Code, list] = {}
    for i in books.invoices:
        if i.number in res.closed or (client and i.client != client):
            continue
        c = next((k for k in _ORDER if k in codes.get(i.number, ())), Code.UNPAID)
        groups.setdefault(c, []).append(i)
    rows, money = [], defaultdict(Decimal)
    for c in _ORDER:
        invs = groups.get(c)
        if not invs:
            continue
        by_cur = defaultdict(Decimal)
        for i in invs:
            # unpaid-type reasons: what is still owed; paid-but-held reasons: the invoice's value
            owed = c in (Code.UNPAID, Code.PARTIAL_PAYMENT, Code.REALISATION_OVERDUE, Code.PAYMENT_BLOCKED,
                         Code.NEEDS_REVIEW, Code.LUT_NOT_IN_FORCE)
            by_cur[i.currency] += (opened.get(i.number) or i.amount) if owed else i.amount
        for k, v in by_cur.items():
            money[k] += v
        rows.append({"Holding it": _WHY[c], "Invoices": len(invs),
                     "Amount": ", ".join(_m(k, v) for k, v in sorted(by_cur.items())),
                     "Example": ", ".join(i.number for i in invs[:3]), "What to do": ACTIONS[c]})
    n = sum(len(v) for v in groups.values())
    if not n:
        return Answer("stuck", client, f"Nothing is stuck{_for(client)}: every invoice is closed.")
    return Answer("stuck", client, f"{n} invoice(s){_for(client)} cannot close yet, worth "
                  f"{', '.join(_m(k, v) for k, v in sorted(money.items()))}. By what is holding each one:", rows)


def t_close(books, res, month=""):
    from .period import bounds, checklist, locked_months, months, view
    have = months(books)
    m = month or (have[-1] if have else f"{books.as_of:%Y-%m}")
    try:
        start, _ = bounds(m)
    except ValueError:
        return t_help(books, res)
    v = view(books, res, m)
    checks = [c for c in checklist(books, res, m, None, tuple(books.log)) if c.key not in ("pack", "razorpay")]
    ok = sum(c.ok for c in checks)
    locked = m in locked_months(books.log)
    signed = [d for d in books.log if d.kind == "signoff" and d.subject == m]
    state = ("locked" if locked else "not locked") + (f", signed off by {signed[-1].note}" if signed and signed[-1].note
                                                       else ", signed off" if signed else ", not signed off")
    rows = [{"Check": c.title, "OK": "yes" if c.ok else "no", "Detail": c.detail} for c in checks]
    return Answer("close", m, f"{start:%B %Y}: {v.issued} invoice(s) issued, {v.closed} closed; INR "
                  f"{group_in(v.received_inr)} received and matched, fees INR {group_in(v.fees_inr)}. "
                  f"The month is {state}. Checklist: {ok} of {len(checks)} done (the Razorpay sync and the CA pack are checked on the Close tab).",
                  rows)


TOOL_FUNCS = {"outstanding": t_outstanding, "deadlines": t_deadlines_for, "client": t_client, "invoice": t_invoice,
              "fees": t_fees, "received": t_received, "queue": t_queue, "forecast": t_forecast,
              "late": t_late, "fira": t_fira, "help": t_help, "fx": t_fx, "audit": t_audit,
              "refund": t_refund, "collect": t_collect, "stuck": t_stuck, "close": t_close}


# --- the month note ----------------------------------------------------------------

def month_note(books: Books, res: CloseResult, ov: Optional[Overview] = None,
               rewrite: Optional[Callable[[str, str], str]] = None) -> tuple[str, str]:
    """A short CFO-style note. Returns (text, written_by). Never raises on odd names."""
    from .draft import safe_name, same_facts
    from .forecast import BUCKETS, forecast
    ov = ov or overview(books, res)
    L = Ledger()
    f_closed = L.add("invoices closed", str(ov.closed))
    f_total = L.add("invoices in the books", str(ov.invoices))
    f_rate = L.add("close rate", f"{ov.close_rate:.0%}")
    f_recv = L.add("received in INR, all periods", f"INR {group_in(ov.received_inr)}")
    month = f"{books.as_of:%Y-%m}"
    f_month = L.add("received in INR in the month of the as-of date",
                    f"INR {group_in(dict(ov.receipts_by_month).get(month, Decimal('0')))}")
    f_fee = L.add("Razorpay fees incl. GST", f"INR {group_in(ov.fees_inr)}")
    lines = [f"{{{{{f_closed}}}}} of {{{{{f_total}}}}} invoices are closed ({{{{{f_rate}}}}}). Received and matched: "
             f"{{{{{f_recv}}}}}, of which {{{{{f_month}}}}} this month; Razorpay fees {{{{{f_fee}}}}}."]
    if ov.outstanding:
        fc = forecast(books, res)
        soon_inr, missing = fc.inr(fc.by_bucket(weighted=True)[BUCKETS[0][2]])
        f_owed = L.add("outstanding by currency", ", ".join(_m(c, v) for c, v in ov.outstanding.items()))
        f_cash = L.add("cash expected within a month, in INR", f"INR {group_in(soon_inr)}")
        for c in missing:
            L.identifiers.add(c)
        lines.append(f"Still owed: {{{{{f_owed}}}}}; about {{{{{f_cash}}}}} of it is expected within a month, from "
                     "clients' own payment habits"
                     + (f" ({', '.join(missing)} not counted: Razorpay has applied no rate for it yet)" if missing else "")
                     + ".")
    else:
        lines.append("Nothing is owed.")
    overdue = sum(1 for d in ov.deadlines if d[4] < 0)
    soon = len(ov.deadlines) - overdue
    if overdue or soon:
        f_over = L.add("invoices past FEMA realisation", str(overdue))
        f_soon = L.add("invoices due for FEMA realisation within ninety days", str(soon))
        lines.append(f"FEMA: {{{{{f_over}}}}} invoice(s) past the realisation date and {{{{{f_soon}}}}} due soon; "
                     "an AD bank can extend the period if asked in time.")
    blocked = ov.queue_by_code.get(Code.PAYMENT_BLOCKED.value, 0)
    if blocked:
        f_blk = L.add("invoices whose payment Razorpay refused", str(blocked))
        lines.append(f"Razorpay refused payment on {{{{{f_blk}}}}} invoice(s): international payments are not "
                     "enabled on the account, so foreign-currency links fail too.")
    order = {"at risk": 0, "paying late": 1, "slow payer": 2}
    risky = sorted((c for c in ov.clients if c.status in order),
                   key=lambda c: (order[c.status], -c.open_amount))[:3]
    watch = ""
    if risky:
        names = [safe_name(c.client) for c in risky]
        L.identifiers.update(names)
        watch = "Watch: " + ", ".join(f"{n} ({c.status})" for n, c in zip(names, risky)) + "."
    body = " ".join(lines + ([watch] if watch else []))
    if check(body, L):              # only an odd name can do this: leave the names out rather than fail
        body = " ".join(lines)
    if rewrite:
        try:
            labels = "\n".join(f"{{{{{k}}}}} = {lab}" for k, (lab, _) in L.facts.items())
            text = rewrite("Rewrite this month-end note for a busy founder, in plain words, under ninety words. "
                           "Use exactly the {{F..}} markers of the note, each once and in the same order, for "
                           "every figure; never type a digit, a number word, a percentage or a date; do not "
                           "advise beyond what the note says. Return only the note.",
                           f"Facts (markers):\n{labels}\n\nNote:\n{body}")
            if text and not check(text, L) and same_facts(text, body):
                return render(text.strip(), L), "model (checked by the number guard)"
        except Exception:  # noqa: BLE001
            pass
    return render(body, L), "template"
