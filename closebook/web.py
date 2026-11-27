"""Run the month from a browser, on your own data folder.

    closebook web                  http://127.0.0.1:8765, your ./data
    closebook web --demo           a synthetic month in a temporary folder

Overview (the month at a glance), Queue (every exception with its drafted
follow-up, a suggested match where one is ambiguous, and the actions that
resolve it), Clients (payment habits), Ask (questions answered from the close),
Closed, Data (uploads, LUTs, Razorpay sync), CA pack, Log (decisions, with undo).

Nothing is sent from here. Every decision is appended to data/decisions.jsonl
and the next close uses it. The server listens on 127.0.0.1 unless --host says
otherwise; on any other host it runs in demo mode only, so no real books or
keys are ever served. Every POST carries a per-run token. No external scripts:
charts are SVG drawn on the server, and the one small script is served from here.
"""

from __future__ import annotations

import html
import os
import secrets
import shutil
import tempfile
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .analytics import overview, svg_columns, svg_donut, svg_hbars, svg_stacked
from .forecast import BLOCKED, BUCKETS, LATE, forecast
from .ask import answer, month_note
from .draft import draft_for, drafter_from_env
from .models import ESCALATION_CODES, Code, Decision, fmt, group_in
from .reconcile import close
from .store import ImportError_, Store, write_sample
from .suggest import suggestions

TOKEN = secrets.token_urlsafe(16)
STATIC = False      # set by `closebook site`: render a read-only snapshot with no working forms
STATIC_TIP = "Read-only snapshot: run Closebook locally to do this"
MAX_UPLOAD = 5 * 1024 * 1024
DEMO_AS_OF = date(2026, 11, 30)
esc = html.escape

CLIENT_FACING = {Code.UNPAID, Code.PARTIAL_PAYMENT, Code.OVERPAID, Code.DUPLICATE_PAYMENT, Code.ON_ACCOUNT}

# The queue, most urgent first.
GROUPS = [
    ("deadlines", "Deadlines and blocked payments", [Code.REALISATION_OVERDUE, Code.PAYMENT_BLOCKED]),
    ("money", "Money and proof of export", [Code.NOT_IN_BANK, Code.FIRA_MISSING, Code.FIRA_MISMATCH,
                                            Code.PARTIAL_PAYMENT, Code.OVERPAID, Code.DUPLICATE_PAYMENT]),
    ("chase", "Chase clients", [Code.UNPAID]),
    ("tax", "Tax review (CA)", [Code.LUT_NOT_IN_FORCE]),
    ("calls", "Needs your call", [Code.AMBIGUOUS_MATCH, Code.CURRENCY_MISMATCH, Code.UNMATCHED_PAYMENT,
                                  Code.ON_ACCOUNT, Code.NEEDS_REVIEW]),
    ("waiting", "Waiting on Razorpay", [Code.AWAITING_SETTLEMENT]),
]
GROUP_OF = {c: k for k, _, cs in GROUPS for c in cs}
QUEUE_PAGE = 60       # items per queue page: drafts are written only for what is shown

CSS = """
*{box-sizing:border-box}
body{font:14.5px/1.5 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:#f3f5f8;color:#18202b}
a{color:#1f5fd1;text-decoration:none}a:hover{text-decoration:underline}
.top{background:#0b1f3a;color:#fff;padding:14px 28px 0}
.brand{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
.brand h1{margin:0;font-size:19px;letter-spacing:-.01em}.brand span{opacity:.75;font-size:13px}
nav{display:flex;gap:2px;margin-top:12px;flex-wrap:wrap}
nav a{color:#c9d3e0;padding:8px 13px;border-radius:7px 7px 0 0;font-size:13.5px}
nav a:hover{text-decoration:none;color:#fff}nav a.on{background:#f3f5f8;color:#0b1f3a;font-weight:600}
nav .n{display:inline-block;min-width:18px;padding:0 5px;margin-left:5px;border-radius:9px;background:#c8382f;
 color:#fff;font-size:11px;text-align:center}
.banner{background:#fff3cd;color:#5c4400;padding:6px 28px;font-size:13px}
main{padding:22px 28px 40px;max-width:1240px}
.grid{display:grid;gap:14px}.g4{grid-template-columns:repeat(4,1fr)}.g2{grid-template-columns:1.3fr 1fr}
.g3{grid-template-columns:repeat(3,1fr)}
@media(max-width:900px){.g4,.g2,.g3{grid-template-columns:1fr}}
.card{background:#fff;border:1px solid #e1e6ed;border-radius:12px;padding:16px 18px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
.card h3{margin:0 0 10px;font-size:14px;color:#4a5565;font-weight:600;text-transform:uppercase;letter-spacing:.04em}
.kpi b{display:block;font-size:24px;letter-spacing:-.02em}.kpi small{color:#5a6573}
.kpi .sub{font-size:13px;color:#5a6573;margin-top:2px}
.donut{display:flex;gap:14px;align-items:center}
.note{font-size:15.5px;line-height:1.6}.by{font-size:12px;color:#6b7686;margin-top:6px}
.chart{width:100%;height:auto}.chart .sv{font-size:11px;fill:#38424f}.chart .sl{font-size:11px;fill:#6b7686}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{border-bottom:1px solid #edf0f4;padding:7px 8px;text-align:left;vertical-align:top}
th{color:#5a6573;font-weight:600;font-size:12.5px;background:#f8fafc}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.p-red{background:#fde8e7;color:#a12a22}.p-amber{background:#fff1d6;color:#8a5a00}
.p-green{background:#e4f4ea;color:#17663a}.p-grey{background:#eef1f5;color:#4a5565}.p-blue{background:#e6efff;color:#1f4fb5}
.bars a{display:flex;align-items:center;gap:10px;padding:5px 0;color:#18202b}
.bars .lbl{width:210px;font-size:13.5px}.bars .bar{flex:1;background:#eef1f5;border-radius:6px;height:12px;overflow:hidden}
.bars .fill{height:100%;background:#4f8fe8}.bars .cnt{width:34px;text-align:right;font-weight:600}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}
.chip{padding:5px 11px;border-radius:16px;background:#fff;border:1px solid #d9dfe7;font-size:13px;color:#2b3542}
.chip.on{background:#0b1f3a;color:#fff;border-color:#0b1f3a}.chip:hover{text-decoration:none;border-color:#9aa7b8}
.search{display:flex;gap:8px;margin-bottom:12px}
.search input{flex:1;padding:8px 12px;border:1px solid #d0d7e1;border-radius:8px;font:inherit}
details.item{background:#fff;border:1px solid #e1e6ed;border-radius:10px;margin:7px 0;padding:10px 14px}
details.item[open]{box-shadow:0 2px 10px rgba(16,24,40,.06)}
summary{cursor:pointer;list-style:none}summary::-webkit-details-marker{display:none}
summary .sub{color:#5a6573}
.code{font:11.5px ui-monospace,SFMono-Regular,Menlo,monospace;background:#eef1f5;border-radius:4px;padding:2px 6px;margin-right:6px}
.esc .code{background:#fff1d6}
.to{color:#5a6573;font-size:13px;margin:8px 0 4px}
pre{white-space:pre-wrap;background:#f6f8fb;border:1px solid #edf0f4;border-radius:8px;padding:11px;font-family:inherit;font-size:14px;line-height:1.55;margin:6px 0}
.sug{background:#eef5ff;border:1px solid #cfe0ff;border-radius:8px;padding:9px 11px;margin:8px 0;font-size:13.5px}
button,select,input{font:inherit;font-size:13.5px}
button{border:1px solid #c3ccd8;background:#fff;border-radius:7px;padding:5px 12px;cursor:pointer;color:#18202b}
button:hover{border-color:#8796aa}button.ok{background:#0b6b3a;color:#fff;border-color:#0b6b3a}
button.pri{background:#1f5fd1;color:#fff;border-color:#1f5fd1}
button:disabled{opacity:.5;cursor:not-allowed}
form.inline{display:inline-flex;gap:6px;align-items:center;margin:4px 8px 4px 0;flex-wrap:wrap}
select,input[type=text],input[type=date],input:not([type]){padding:5px 8px;border:1px solid #d0d7e1;border-radius:7px}
.muted{color:#5a6573;font-size:13px}.done{opacity:.55}
.msg{background:#e4f4ea;border:1px solid #a9d9bb;border-radius:9px;padding:9px 13px;margin-bottom:14px}
.err{background:#fde8e7;border-color:#f2b3ae}
.ask{display:flex;gap:8px}.ask input{flex:1;padding:11px 14px;font-size:15px;border:1px solid #c9d2de;border-radius:10px}
.answer{font-size:16px;line-height:1.6;margin:4px 0 10px}
.empty{padding:30px;text-align:center;color:#5a6573}
.tight td:not(:nth-child(3)){white-space:nowrap}
.mono{font:12.5px ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all}
"""

JS = """
document.addEventListener('click', function (e) {
  var b = e.target.closest('[data-copy]');
  if (!b) return;
  var el = document.getElementById(b.getAttribute('data-copy'));
  if (el && navigator.clipboard) { navigator.clipboard.writeText(el.innerText); b.textContent = 'Copied'; }
});
"""


class App:
    def __init__(self, data, demo: bool = False, env_root: Path = Path(".")):
        self.demo, self.env_root = demo, env_root
        self.tmp = None
        if demo:
            self.tmp = Path(tempfile.mkdtemp(prefix="closebook-demo-"))
            write_sample(self.tmp)
            data = self.tmp
        self.store = Store(Path(data))
        self.store.init()
        self.as_of = DEMO_AS_OF if demo else None
        # The demo is synthetic, so it may use a model key from .env too: that is how to see the AI work.
        self.model = drafter_from_env(self._env())
        self.public_demo = False          # set by serve() when the demo listens beyond localhost
        import threading
        self._lock = threading.RLock()
        self._cache: dict = {}

    def _env(self) -> dict:
        p = self.env_root / ".env"
        out = {}
        if p.exists():
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
        return out

    def _fingerprint(self) -> tuple:
        """Every file in the data folder (name, size, mtime), so any change invalidates the cache."""
        out = []
        stack, seen = [self.store.root], set()
        while stack:
            d = stack.pop()
            real = os.path.realpath(d)
            if real in seen:            # a symlink loop
                continue
            seen.add(real)
            try:
                entries = list(os.scandir(d))
            except (FileNotFoundError, NotADirectoryError, PermissionError):
                continue
            for e in entries:
                try:
                    if e.is_dir():          # symlinks followed, as the store follows them
                        if e.name not in ("pack", "previous"):
                            stack.append(e.path)
                    elif e.is_file():
                        st = e.stat()
                        out.append((e.path, st.st_size, st.st_mtime_ns))
                except OSError:
                    continue
        return (self.as_of or date.today(), tuple(sorted(out)))

    def _current(self) -> dict:
        """The cache for the data folder as it is now (call with the lock held)."""
        fp = self._fingerprint()
        if self._cache.get("fp") != fp:
            b = self.store.books(as_of=self.as_of)
            self._cache = {"fp": fp, "books": (b, close(b))}
        return self._cache

    def books_close(self):
        """The books and their close, computed once per state of the data folder, not once per call."""
        with self._lock:
            return self._current()["books"]

    def memo(self, key: str, fn):
        """A result derived from the close (forecast, suggestions, audit ...), cached with exactly the
        books it was computed from: the lock is held from fingerprint to result, so a write in between
        can never leave an old answer next to new books."""
        with self._lock:
            c = self._current()
            if key not in c:
                c[key] = fn(*c["books"])
            return c[key]

    def run(self):
        """(books, close, drafts): drafts are written on first use, from the same books as the close."""
        app = self

        def make(b, r):
            not_due = {e.invoice for e in forecast(b, r).items if e.not_due}

            class Drafts(dict):
                def __missing__(self, key):
                    e = next(x for x in r.exceptions if (x.code.value, x.subject) == key)
                    d = draft_for(e, b, app.model if e.code in CLIENT_FACING else None,
                                  e.code == Code.UNPAID and e.subject in not_due, r)
                    self[key] = d
                    return d
            return Drafts()
        with self._lock:
            c = self._current()
            if "drafts" not in c:
                c["drafts"] = make(*c["books"])
            return (*c["books"], c["drafts"])

    def link_caller(self):
        """(caller, key id) for Razorpay payment links; (None, "") in the demo, which simulates them."""
        if self.demo:
            return None, ""
        from .chase import caller_from_env
        return caller_from_env(self.env_root)


# --- pieces -------------------------------------------------------------------------

def _form(action: str, fields: dict, button: str, cls: str = "", extra: str = "") -> str:
    if STATIC:
        return f'<span class="inline"><button class="{cls}" disabled title="{STATIC_TIP}">{esc(button)}</button></span>'
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(str(v))}">' for k, v in fields.items())
    return (f'<form class="inline" method="post" action="{action}"><input type="hidden" name="token" '
            f'value="{TOKEN}">{hidden}{extra}<button class="{cls}">{esc(button)}</button></form>')


def _pill(text: str, tone: str) -> str:
    return f'<span class="pill p-{tone}">{esc(text)}</span>'


def inr(x) -> str:
    """₹ with Indian grouping; a negative amount reads −₹1,234.00, never ₹-1,234.00."""
    x = Decimal(str(x))
    return ("−₹" if x < 0 else "₹") + group_in(abs(x))


STATUS_TONE = {"at risk": "red", "paying late": "amber", "slow payer": "amber", "no payments yet": "grey",
               "on time": "green", "all paid": "green"}


def _table(rows: list[dict], empty: str = "Nothing to show.") -> str:
    if not rows:
        return f'<p class="muted">{esc(empty)}</p>'
    head = "".join(f"<th>{esc(k)}</th>" for k in rows[0])
    body = "".join("<tr>" + "".join(f"<td>{esc(str(v))}</td>" for v in r.values()) + "</tr>" for r in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def _layout(app: App, tab: str, body: str, msg: str = "", err: bool = False, queue_n: int = 0) -> str:
    try:
        cfg = app.store.config()
    except ImportError_:
        cfg = {}
    tabs = [("overview", "Overview"), ("queue", "Queue"), ("collect", "Collections"), ("close", "Close"),
            ("controls", "FX · Audit · Refund"), ("clients", "Clients"), ("ask", "Ask"), ("closed", "Closed"),
            ("data", "Data"), ("pack", "CA pack"), ("log", "Log")]
    nav = "".join(f'<a class="{"on" if t == tab else ""}" href="/?tab={t}">{n}'
                  + (f'<span class="n">{queue_n}</span>' if t == "queue" and queue_n else "") + "</a>"
                  for t, n in tabs)
    banner = ('<div class="banner">Demo: a synthetic month in a temporary folder. Nothing here is real, '
              'and it resets when the server restarts.</div>' if app.demo else "")
    if STATIC:
        banner = ('<div class="banner">A read-only snapshot of the demo month: synthetic data, nothing real. '
                  'Buttons are off here; to resolve items, create payment links, ask any question or upload your '
                  'own files, run it locally: <b>pip install -e .</b> then <b>python -m closebook web --demo</b>. '
                  '<a href="https://github.com/Repo-pr/closebook">Source and README</a></div>')
    note = f'<div class="msg{" err" if err else ""}">{esc(msg)}</div>' if msg else ""
    where = "demo data" if app.demo else esc(str(app.store.root))
    ai = "AI on" if app.model else "AI off: templates and keyword matching"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Closebook</title><link rel="icon" href="data:,"><style>{CSS}</style>
<script src="{'app.js' if STATIC else '/app.js'}" defer></script></head><body>
<div class="top"><div class="brand"><h1>Closebook</h1><span>{esc(cfg.get('business') or 'Month-end close')} · {where}
· {ai} · nothing is sent from this page</span></div><nav>{nav}</nav></div>{banner}
<main>{note}{body}</main></body></html>"""


# --- pages ----------------------------------------------------------------------------

def page_overview(app: App, q: dict) -> str:
    b, r = app.books_close()
    ov = app.memo("overview", overview)
    note, by = month_note(b, r, ov, app.model)
    overdue = sum(1 for d in ov.deadlines if d[4] < 0)
    soon = len(ov.deadlines) - overdue
    calls = sum(n for c, n in ov.queue_by_code.items() if Code(c) in (Code.AMBIGUOUS_MATCH, Code.UNMATCHED_PAYMENT))
    review_n = ov.queue_by_code.get(Code.NEEDS_REVIEW.value, 0)
    owed = "".join(f"<div>{esc(fmt(c, v))}</div>" for c, v in ov.outstanding.items()) or "<div>nothing</div>"
    kpis = f"""
<div class="grid g4">
 <div class="card kpi donut">{svg_donut(ov.closed, ov.invoices, 92)}<div><b>{ov.closed}<small> / {ov.invoices}</small></b>
   <div class="sub">invoices closed: invoice, payment, e-FIRA and bank agree</div></div></div>
 <div class="card kpi"><h3>Received</h3><b>₹{esc(group_in(ov.received_inr))}</b>
   <div class="sub">matched to invoices · fees ₹{esc(group_in(ov.fees_inr))} incl. GST ₹{esc(group_in(ov.gst_on_fees_inr))}</div></div>
 <div class="card kpi"><h3>Still owed</h3><div style="font-size:16px;font-weight:600">{owed}</div></div>
 <div class="card kpi"><h3>FEMA realisation</h3><b>{overdue} <small>overdue</small></b>
   <div class="sub">{soon} due within 90 days · <a href="/?tab=ask&amp;q=FEMA+deadlines">see dates</a></div>
   <div class="sub">{calls} payment(s) to place and {review_n} invoice(s) they may settle ·
   <a href="/?tab=queue&amp;g=calls">resolve</a></div></div>
</div>"""
    note_card = (f'<div class="card" style="margin-top:14px"><h3>This month, in brief</h3><div class="note">{esc(note)}</div>'
                 f'<div class="by">Written by {esc(by)}. Every figure is computed by Closebook, not by a model.</div></div>')
    groups = []
    counts = Counter(GROUP_OF[Code(c)] for c, n in ov.queue_by_code.items() for _ in range(n))
    top = max(counts.values()) if counts else 1
    for k, title, _ in GROUPS:
        n = counts.get(k, 0)
        groups.append(f'<a href="/?tab=queue&amp;g={k}"><span class="lbl">{esc(title)}</span><span class="bar">'
                      f'<span class="fill" style="display:block;width:{100 * n / top:.0f}%"></span></span>'
                      f'<span class="cnt">{n}</span></a>')
    dl_rows = [{"Due": f"{d:%d %b %Y}", "Invoice": n, "Client": w, "Open": fmt(w.rsplit(" · ", 1)[-1], a),
                "Status": (f"{-left} days overdue" if left < 0 else f"{left} days left")}
               for d, n, w, a, left in ov.deadlines[:8]]
    watch = [c for c in ov.clients if c.status not in ("on time", "all paid")][:6]
    watch_rows = "".join(
        f"<tr><td><a href=\"/?tab=ask&amp;q={quote(c.client)}\">{esc(c.client)}</a></td><td>{esc(fmt(c.currency, c.open_amount))}</td>"
        f"<td>{'—' if c.median_days is None else str(c.median_days) + ' days'}</td><td>{_pill(c.status, STATUS_TONE[c.status])}</td></tr>"
        for c in watch)
    fc = app.memo("forecast", forecast)
    raw = fc.by_bucket()
    late_n = sum(1 for e in fc.items if e.bucket == LATE)
    blk_n = sum(1 for e in fc.items if e.bucket == BLOCKED)
    soon_items = sorted((e for e in fc.items if e.bucket == BUCKETS[0][2]), key=lambda e: (e.expected, e.invoice))
    soon_rows = "".join(
        f"<tr><td>{e.expected:%d %b}</td><td>{esc(e.invoice)}</td><td>{esc(e.client)}</td>"
        f"<td>{esc(fmt(e.currency, e.amount))}</td><td>{e.likelihood:.0%}</td></tr>" for e in soon_items[:7])
    extra = []
    if late_n:
        extra.append(f"{late_n} late invoice(s) ({esc(', '.join(fmt(c, v) for c, v in sorted(raw[LATE].items())))}) "
                     "are well past their client's habit and get no date")
    if blk_n:
        extra.append(f"{blk_n} blocked by Razorpay cannot arrive until it accepts the payment")
    if fc.left_out:
        extra.append(f"{len(fc.left_out)} left out: a payment may already cover them")
    bars = [(k, v, "#0b6b3a") for k, v in fc.inr_by_bucket()]
    bars += [(lbl, fc.inr(raw[key])[0], "#9aa7b8") for lbl, key in (("Late, no date", LATE), ("Blocked", BLOCKED))
             if raw[key]]
    forecast_row = f"""
<div class="grid g2" style="margin-top:14px">
 <div class="card"><h3>Cash expected in (INR, estimate)</h3>{svg_hbars(bars)}
  <p class="muted">Green: weighted by each client's own payment habit and record, at the latest rates Razorpay applied.
  Grey: open but not dated, shown at face value and not counted.
  {esc('; '.join(extra)) + '.' if extra else ''} <a href="/?tab=ask&amp;q=How+much+cash+do+we+expect+next+month%3F">details</a></p></div>
 <div class="card"><h3>Expected in the next 30 days</h3>{('<table class="tight"><tr><th>Around</th><th>Invoice</th><th>Client</th><th>Open</th><th>Client pays</th></tr>' + soon_rows + '</table>') if soon_rows else '<p class="muted">Nothing is due by habit in the next 30 days.</p>'}</div>
</div>"""
    from .audit import run as audit_run
    from .collect import schedule
    from .fx import report as fx_report
    from .refund import build as refund_build
    from .fx import quarter_report
    fxr = app.memo("fx_q", quarter_report)
    aud = app.memo("audit", lambda b, r: audit_run(b, r, b.config.get("razorpay_contract")))
    rfd = app.memo("refund", lambda b, r: refund_build(b, r, config=b.config))
    todo = sum(1 for x in app.memo("schedule", lambda b, r: schedule(b, r, b.log)) if x.action_on <= b.as_of)
    over = aud.total("overcharge") + aud.total("above_usual")
    controls_row = f"""
<div class="grid g4" style="margin-top:14px">
 <div class="card kpi"><h3>FX this quarter</h3><b>{esc(inr(fxr.gain)) if fxr.realised else '—'}</b>
  <div class="sub">{('of which Razorpay conversion ' + esc(inr(fxr.total('markup')))) if fxr.realised else 'add reference rates'}
  · <a href="/?tab=controls">details</a></div></div>
 <div class="card kpi"><h3>Razorpay audit</h3><b>{esc(inr(over))}</b>
  <div class="sub">fees above the agreed rate · {aud.count('late_settlement')} late settlement(s) ·
  <a href="/?tab=controls">evidence</a></div></div>
 <div class="card kpi"><h3>GST refund this quarter</h3><b>{esc(inr(rfd.amount)) if rfd.amount is not None else len(rfd.rows)}</b>
  <div class="sub">{len(rfd.rows)} eligible invoice(s){'' if rfd.amount is not None else ' · enter Net ITC to compute'} ·
  <a href="/?tab=controls">statement</a></div></div>
 <div class="card kpi"><h3>Collections today</h3><b>{todo}</b>
  <div class="sub">messages and letters due · <a href="/?tab=collect">open</a></div></div>
</div>"""
    charts = f"""
<div class="grid g2" style="margin-top:14px">
 <div class="card"><h3>Received by month (INR)</h3>{svg_columns(ov.receipts_by_month)}</div>
 <div class="card"><h3>The queue</h3><div class="bars">{''.join(groups)}</div></div>
</div>
{forecast_row}
{controls_row}
<div class="grid g2" style="margin-top:14px">
 <div class="card"><h3>Still owed, by age</h3>{svg_stacked(ov.ageing)}</div>
 <div class="card"><h3>Clients to watch</h3>{('<table><tr><th>Client</th><th>Open</th><th>Pays in</th><th></th></tr>' + watch_rows + '</table>') if watch else '<p class="muted">Every client pays on time.</p>'}</div>
</div>
<div class="card" style="margin-top:14px"><h3>FEMA deadlines (overdue or within 90 days)</h3>{_table(dl_rows, "None.")}
<p class="muted">From the dated FEMA table read on 5 November 2026. An AD bank can extend a period on request.</p></div>"""
    return kpis + note_card + charts


def page_queue(app: App, q: dict) -> str:
    b, r, drafts = app.run()
    sug = app.memo("suggestions", suggestions)
    habit_due = app.memo("habit_due", lambda b, r: {e.invoice: e for e in forecast(b, r).items if e.not_due})
    from .analytics import open_amounts
    from .chase import load as load_links
    opened = open_amounts(b, r)
    links = load_links(app.store.root)
    intl_refused = sum(1 for a in b.attempts if a.error_reason == "international_transaction_not_allowed")
    decided = {(d.code, d.subject): d.kind for d in app.store.active_decisions() if d.kind in ("approved", "dismissed")}
    g = q.get("g", "")
    needle = q.get("q", "").strip().lower()
    linked = {l.invoice_number for l in r.links}
    invs = {i.number: i for i in b.invoices}
    pays = {p.payment_id: p for p in b.payments}
    open_by_cur = defaultdict(list)
    for i in sorted(b.invoices, key=lambda i: i.issue_date):
        if i.number not in linked:
            open_by_cur[i.currency].append(i)

    def label(n):
        i = invs.get(n)
        return f"{n} · {i.issue_date:%d %b %Y} · {fmt(i.currency, i.amount)}" if i else n

    def who(e):
        i = invs.get(e.subject)
        p = pays.get(e.subject)
        return (i.client if i else (p.payer if p else "")).lower()

    counts = Counter(GROUP_OF[e.code] for e in r.exceptions)
    chips = [f'<a class="chip{" on" if not g else ""}" href="/?tab=queue">All · {len(r.exceptions)}</a>']
    chips += [f'<a class="chip{" on" if g == k else ""}" href="/?tab=queue&amp;g={k}">{esc(t)} · {counts.get(k, 0)}</a>'
              for k, t, _ in GROUPS if counts.get(k)]
    search = "" if STATIC else (f'<form class="search" method="get"><input type="hidden" name="tab" value="queue">'
              f'<input type="hidden" name="g" value="{esc(g)}"><input name="q" value="{esc(q.get("q", ""))}" '
              f'placeholder="Search an invoice, payment, client or text…"><button>Search</button></form>')
    sections = defaultdict(list)
    shown = 0
    order = {c: n for n, c in enumerate(c for _, _, cs in GROUPS for c in cs)}
    def not_due(e):
        return e.code == Code.UNPAID and e.subject in habit_due

    matching = [e for e in sorted(r.exceptions, key=lambda e: (order[e.code], e.subject not in sug, not_due(e), e.subject))
                if (not g or GROUP_OF[e.code] == g)
                and (not needle or needle in f"{e.subject} {e.detail} {who(e)}".lower())]
    try:
        page = max(1, int(q.get("p", "1")))
    except ValueError:
        page = 1
    pages = max(1, -(-len(matching) // QUEUE_PAGE))
    page = min(page, pages)
    for e in matching[(page - 1) * QUEUE_PAGE: page * QUEUE_PAGE]:
        k = GROUP_OF[e.code]
        shown += 1
        d = drafts[(e.code.value, e.subject)]
        state = decided.get((e.code.value, e.subject))
        cls = "item " + ("esc " if e.code in ESCALATION_CODES else "") + ("done" if state else "")
        acts = []
        s_box = ""
        s = sug.get(e.subject)
        if s:
            tone = "green" if s.confidence == "high" else "amber"
            s_box = (f'<div class="sug"><b>Suggested:</b> {esc(", ".join(s.invoices))} '
                     f'{_pill(s.confidence + " confidence", tone)}<br><span class="muted">{esc(s.reason)}</span><br>'
                     + _form("/resolve", {"kind": "link", "payment_id": e.subject, "invoices": ",".join(s.invoices),
                                          "note": f"accepted suggestion ({s.confidence})"},
                             "Link suggested", "pri") + "</div>")
        if e.code in (Code.UNPAID, Code.PARTIAL_PAYMENT) and e.subject in opened:
            l = links.get(e.subject)
            if l and l.open and l.amount == opened[e.subject]:
                s_box += (f'<div class="sug"><b>Payment link</b> {_pill(l.status, "green")}'
                          + (" " + _pill("simulated in the demo: not created at Razorpay", "amber") if l.simulated else "")
                          + f'<br><span class="mono">{esc(l.url)}</span> · {esc(fmt(l.currency, l.amount))} · '
                          f'reference {esc(l.reference)}<br><span class="muted">It is in the draft below. Razorpay '
                          'notifies no one; when the client pays, the payment carries this invoice number and '
                          'matches at the next sync.</span><br>'
                          + _form("/chase/cancel", {"invoice": e.subject}, "Cancel link") + "</div>")
            else:
                warn = ""
                if e.subject in invs and invs[e.subject].currency != "INR" and intl_refused:
                    warn = (f'<span class="muted">Razorpay refused {intl_refused} international payment(s) on this '
                            f'account: a {esc(invs[e.subject].currency)} link will fail the same way until '
                            'international payments are enabled.</span>')
                acts.append(_form("/chase", {"invoice": e.subject},
                                  f"Create Razorpay payment link · {fmt(invs[e.subject].currency, opened[e.subject])}",
                                  "pri") + warn)
        if e.code == Code.AMBIGUOUS_MATCH and e.candidates:
            opts = "".join(f'<option value="{esc(c)}">{esc(label(c))}</option>' for c in e.candidates)
            acts.append(_form("/resolve", {"kind": "link", "payment_id": e.subject}, "Link", "ok",
                              f'<select name="invoices">{opts}</select>'))
        if e.code == Code.REALISATION_OVERDUE:
            acts.append('<a class="chip" href="/?tab=collect">AD-bank extension letter →</a>')
        if e.code == Code.CURRENCY_MISMATCH and e.candidates:
            acts.append(_form("/resolve", {"kind": "link_fx", "payment_id": e.subject,
                                           "invoices": ",".join(e.candidates)},
                              f"Settles {', '.join(e.candidates)} in full", "ok"))
        if e.code in (Code.UNMATCHED_PAYMENT, Code.ON_ACCOUNT):
            p = pays.get(e.subject)
            cands = open_by_cur.get(p.currency, []) if p else []
            if cands:          # the nearest amounts first; a long list helps nobody
                cands = sorted(cands, key=lambda i: (abs(i.amount - p.net), i.issue_date))[:40]
                opts = "".join(f'<option value="{esc(i.number)}">{esc(label(i.number))} · {esc(i.client)}</option>'
                               for i in cands[:200])
                acts.append(_form("/resolve", {"kind": "link", "payment_id": e.subject}, "Link", "ok",
                                  f'<select name="invoices">{opts}</select>'))
        if e.code in (Code.UNMATCHED_PAYMENT, Code.AMBIGUOUS_MATCH, Code.ON_ACCOUNT, Code.CURRENCY_MISMATCH):
            acts.append(_form("/resolve", {"kind": "not_revenue", "payment_id": e.subject}, "Not revenue"))
        acts.append(_form("/resolve", {"kind": "accept", "code": e.code.value, "subject": e.subject},
                          "Sign off", extra='<input name="note" placeholder="note, e.g. CA reviewed" size="20">'))
        did = f"d-{abs(hash((e.code.value, e.subject)))}"
        acts.append(f'<button type="button" data-copy="{did}">Copy draft</button>')
        acts.append(_form("/resolve", {"kind": "approved", "code": e.code.value, "subject": e.subject},
                          "Approve draft" if d.to in ("client", "Razorpay support", "CA") else "Mark done"))
        acts.append(_form("/resolve", {"kind": "dismissed", "code": e.code.value, "subject": e.subject}, "Dismiss"))
        refused = (" · a model draft was refused: " + "; ".join(d.refused)) if d.refused else ""
        nxt = ("Not due by this client's habit: no reminder yet. Send the invoice summary, with a payment link "
               "if you like, or wait." if not_due(e) else e.action)
        has_link = bool(links.get(e.subject) and links[e.subject].open and e.code in (Code.UNPAID, Code.PARTIAL_PAYMENT))
        sections[k].append(f"""<details class="{cls}"{' open' if STATIC and has_link else ''}><summary><span class="code">{esc(e.code.value)}</span>
<b>{esc(e.subject)}</b> <span class="sub">· {esc(e.detail)}</span>{(' ' + _pill('draft ' + state, 'grey')) if state else ''}
{(' ' + _pill('suggestion', 'blue')) if s else ''}{(' ' + _pill('payment link', 'blue')) if has_link else ''}{(' ' + _pill('not due yet · expected around ' + format(habit_due[e.subject].expected, '%d %b'), 'green')) if not_due(e) else ''}</summary>{s_box}
<p class="to">To <b>{esc(d.to)}</b> · {esc(d.title)} · drafted by {esc(d.drafter)}{esc(refused)}</p>
<pre id="{did}">{esc(d.body)}</pre><p class="muted">Next action: {esc(nxt)}</p>{''.join(acts)}</details>""")
    out = [f'<div class="chips">{"".join(chips)}</div>', search]
    blocked_inv = sorted({e.subject for e in r.exceptions if e.code == Code.PAYMENT_BLOCKED})
    if len(blocked_inv) > 1 and not needle:
        out.append(f'<div class="msg err"><b>One cause, {len(blocked_inv)} invoices:</b> Razorpay refused '
                   f'{intl_refused} international payment attempt(s) because international payments are not '
                   'enabled on this account. Enabling them (Razorpay dashboard → Account &amp; Settings, with KYC) '
                   'fixes all of these at once; until then any foreign-currency link fails the same way.</div>')
    for k, title, _ in GROUPS:
        if sections.get(k):
            out.append(f'<h3 style="margin:18px 0 6px">{esc(title)} <span class="muted">({len(sections[k])})</span></h3>')
            out += sections[k]
    if pages > 1:
        base = f"/?tab=queue&amp;g={quote(g)}&amp;q={quote(q.get('q', ''))}"
        nav = []
        if page > 1:
            nav.append(f'<a class="chip" href="{base}&amp;p={page - 1}">← previous</a>')
        nav.append(f'<span class="muted">page {page} of {pages} · {len(matching)} items</span>')
        if page < pages:
            nav.append(f'<a class="chip" href="{base}&amp;p={page + 1}">next →</a>')
        out.append(f'<div class="chips" style="margin-top:12px;align-items:center">{" ".join(nav)}</div>')
    if not shown:
        if not b.invoices:
            out.append('<div class="card empty">No invoices yet. Add them on the <a href="/?tab=data">Data</a> tab '
                       '(invoices CSV, bank statement, e-FIRAs), or sync Razorpay.</div>')
        else:
            out.append('<div class="card empty">Nothing here. ' + ("The month is closed." if not (g or needle) else
                       'Try another filter.') + "</div>")
    out.append('<p class="muted">Figures in drafts are filled in by code; a drafter that types a number is refused. '
               'Link, Not revenue and Sign off change the next close; drafts are never sent from here.</p>')
    return "".join(out)


def page_clients(app: App, q: dict) -> str:
    b, r = app.books_close()
    ov = app.memo("overview", overview)
    rows = "".join(
        f"<tr><td><a href=\"/?tab=ask&amp;q={quote(c.client)}\">{esc(c.client)}</a></td><td>{esc(c.currency)}</td>"
        f"<td>{c.invoices}</td><td>{c.paid}</td><td>{esc(fmt(c.currency, c.open_amount))}</td>"
        f"<td>{'—' if c.median_days is None else str(c.median_days) + ' days'}</td><td>{c.late}</td><td>{c.issues}</td>"
        f"<td>{_pill(c.status, STATUS_TONE[c.status])}</td></tr>" for c in ov.clients)
    return (f'<div class="card"><h3>Clients</h3><table><tr><th>Client</th><th>Currency</th><th>Invoices</th>'
            f'<th>Paid</th><th>Open</th><th>Usually pays in</th><th>Late</th><th>Open issues</th><th>Status</th></tr>{rows}</table>'
            '<p class="muted">"Usually pays in" is the median days from invoice to first payment, over matched payments. '
            'At risk: an invoice past its FEMA realisation date. Paying late: an unpaid invoice older than the '
            "client's own habit plus a fortnight. Slow payer: usually over 45 days. The same habit drives the "
            'suggested match.</p></div>')


def page_ask(app: App, q: dict) -> str:
    b, r = app.books_close()
    question = q.get("q", "").strip()[:300]
    open_inv = next((i.number for i in b.invoices if i.number not in r.closed), b.invoices[0].number if b.invoices else "")
    top_client = max(((i.client, i.amount) for i in b.invoices), key=lambda x: x[1], default=("", 0))[0]
    examples = [f"How much does {top_client.split()[0]} owe?" if top_client else "What is outstanding?",
                "Which FEMA deadlines are coming up?", f"Where is {open_inv}?" if open_inv else "What needs attention?",
                "How much cash do we expect next month?", "How much did we pay Razorpay in fees?",
                "How much did we lose on exchange?", "Did Razorpay overcharge us?", "GST refund kitna milega?",
                "Whom to chase today?", "Which invoices are stuck?", f"Is {b.as_of:%B} locked?",
                "How much came in each month?", "What needs my attention?",
                f"{top_client.split()[0]} ka kitna baki hai?" if top_client else "Kitna baki hai?"]
    chips = "".join(f'<a class="chip" href="/?tab=ask&amp;{urlencode({"q": e})}">{esc(e)}</a>' for e in examples)
    form = (f'<form class="ask" method="get"><input type="hidden" name="tab" value="ask">'
            f'<input name="q" value="{esc(question)}" placeholder="Ask about your books, in English or Hinglish…" autofocus>'
            f'<button class="pri">Ask</button></form><div class="chips" style="margin-top:10px">{chips}</div>')
    if STATIC:
        form = (f'<div class="ask"><input value="{esc(question)}" disabled placeholder="Typed questions need the app '
                f'running locally: pick an example"><button class="pri" disabled title="{STATIC_TIP}">Ask</button></div>'
                f'<div class="chips" style="margin-top:10px">{chips}</div>')
    res = ""
    if question:
        a = answer(question, b, r, app.model)
        how = ("A model chose the question; Closebook computed the answer." if a.understood_by == "model"
               else "Understood by keyword matching; Closebook computed the answer.")
        res = (f'<div class="card" style="margin-top:14px"><div class="answer">{esc(a.text)}</div>'
               f'{_table(a.rows[:60])}<p class="by">{esc(how)} {esc(a.note)}</p></div>')
    return (f'<div class="card"><h3>Ask your books</h3>{form}<p class="muted">Answers come only from the close: '
            'no figure is typed by a model. Questions Closebook can answer: what is owed (overall or by client), '
            'FEMA deadlines, one invoice, one client, fees, money received by month, and the queue.</p></div>' + res)


def page_closed(app: App, q: dict) -> str:
    b, r = app.books_close()
    inv = {i.number: i for i in b.invoices}
    by = defaultdict(list)
    for l in r.links:
        by[l.invoice_number].append(l)
    trs = "".join(
        f"<tr><td>{esc(n)}</td><td>{esc(inv[n].client)}</td><td>{esc(fmt(inv[n].currency, inv[n].amount))}</td>"
        f"<td>{esc(', '.join(l.payment_id for l in by[n])) or '—'}</td>"
        f"<td>{''.join(_pill(m, 'blue' if m == 'MANUAL' else 'grey') for m in sorted({l.method.value for l in by[n]}))}</td>"
        f"<td class='muted'>{esc(' · '.join(ev for l in by[n] for ev in l.evidence))}</td></tr>"
        for n in r.closed)
    signed = "".join(f"<tr><td>{esc(e.subject)}</td><td>{esc(e.code.value)}</td><td>{esc(e.detail)}</td></tr>"
                     for e in r.accepted)
    out = (f'<div class="card"><h3>Closed: every record agrees ({len(r.closed)})</h3><table><tr><th>Invoice</th>'
           f"<th>Client</th><th>Amount</th><th>Payments</th><th>Match</th><th>Evidence</th></tr>{trs}</table></div>")
    if signed:
        out += (f'<div class="card" style="margin-top:14px"><h3>Signed off by a person</h3><table><tr><th>Subject</th>'
                f"<th>Code</th><th>Detail</th></tr>{signed}</table></div>")
    return out


def _upload(kind: str, label: str) -> str:
    if STATIC:
        return f'<button class="ok" disabled title="{STATIC_TIP}">Upload {label}</button>'
    return (f'<form class="inline" method="post" action="/upload" enctype="multipart/form-data">'
            f'<input type="hidden" name="token" value="{TOKEN}"><input type="hidden" name="kind" value="{kind}">'
            f'<input type="file" name="file" accept=".csv" required><button class="ok">Upload {label}</button></form>')


def page_data(app: App, q: dict) -> str:
    s = app.store
    b = app.books_close()[0]
    luts = "".join(f"<li>{esc(l.arn)}: {l.valid_from:%d %b %Y} to {l.valid_to:%d %b %Y}</li>" for l in s.luts()) or "<li>none</li>"
    last = s.root / "razorpay" / "last_sync.json"
    last_txt = esc(last.read_text(encoding="utf-8")) if last.exists() else "never"
    off = " (off in the demo)" if app.demo else ""
    counts = [("Invoices", len(b.invoices)), ("Bank credits", len(b.bank)), ("e-FIRAs", len(b.firas)),
              ("Razorpay payments", len(b.payments)), ("Refused attempts", len(b.attempts)),
              ("Settlements", len(b.settlements))]
    tiles = "".join(f'<div class="card kpi"><b>{n}</b><div class="sub">{esc(k)}</div></div>' for k, n in counts)
    return f"""<div class="grid g3" style="grid-template-columns:repeat(6,1fr)">{tiles}</div>
<div class="card" style="margin-top:14px"><h3>Upload</h3>
{_upload('invoices', 'invoices CSV')}<br>{_upload('bank', 'bank statement CSV')}<br>{_upload('fira', 'e-FIRA CSV')}<br>{_upload('rates', 'reference rates CSV')}
<p class="muted">Columns are read by name ("Narration", "Particulars" or "Description" all work), account-detail lines
above the header are skipped, and Indian number formats are understood. A file that does not import is refused with
the column names that would work, and is not kept.</p></div>
<div class="grid g2" style="margin-top:14px">
<div class="card"><h3>Letters of Undertaking</h3><ul>{luts}</ul>
<form class="inline" method="post" action="/lut"><input type="hidden" name="token" value="{TOKEN}">
<input name="arn" placeholder="ARN" required size="18"><input name="start" type="date" required>
<input name="end" type="date" required><button class="ok" {'disabled' if STATIC else ''}>Add LUT</button></form></div>
<div class="card"><h3>Razorpay sync{off}</h3>
<form class="inline" method="post" action="/sync"><input type="hidden" name="token" value="{TOKEN}">
From <input name="start" type="date" required> to <input name="end" type="date" required>
<button class="ok" {'disabled' if app.demo or STATIC else ''}>Sync</button></form>
<p class="muted">Read-only. Uses RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET from .env. Also refreshes the status of
payment links. Last sync:</p><pre>{last_txt}</pre></div></div>
{links_card(app, b)}
{webhooks_card(app)}"""


def links_card(app: App, b) -> str:
    from .chase import load, to_cancel
    links = load(app.store.root)
    if not links:
        return ('<div class="card" style="margin-top:14px"><h3>Razorpay payment links</h3><p class="muted">None yet. '
                'Create one from an unpaid invoice in the Queue (Chase clients).</p></div>')
    stale = {l.invoice for l in to_cancel(links, b, app.books_close()[1])}
    rows = "".join(
        f"<tr><td>{esc(l.invoice)}</td><td>{esc(fmt(l.currency, l.amount))}</td><td class='mono'>{esc(l.url)}</td>"
        f"<td>{_pill(l.status, 'green' if l.open else 'grey')}{' ' + _pill('simulated', 'amber') if l.simulated else ''}"
        f"{' ' + _pill('invoice no longer open: cancel', 'red') if l.invoice in stale else ''}</td>"
        f"<td>{esc(l.created[:10])}</td><td>{_form('/chase/cancel', {'invoice': l.invoice}, 'Cancel') if l.open else ''}</td></tr>"
        for l in sorted(links.values(), key=lambda l: l.created, reverse=True))
    return (f'<div class="card" style="margin-top:14px"><h3>Razorpay payment links ({len(links)})</h3>'
            f'<table><tr><th>Invoice</th><th>Amount</th><th>Link</th><th>Status</th><th>Created</th><th></th></tr>{rows}</table>'
            '<p class="muted">Created only when you click, for exactly the open amount, with Razorpay notifications off. '
            'A link whose invoice has since been paid another way is marked for cancelling, so no client can pay twice.</p></div>')


def webhooks_card(app: App) -> str:
    from .webhook import recent
    rows = "".join(f"<tr><td>{esc(e.get('received_at', ''))}</td><td>{esc(e.get('event', ''))}</td>"
                   f"<td class='mono'>{esc(', '.join(e.get('ids', [])))}</td><td>{esc(e.get('outcome', ''))}</td></tr>"
                   for e in recent(app.store.root / "razorpay"))
    table = (f"<table><tr><th>Received (UTC)</th><th>Event</th><th>Ids</th><th>Applied</th></tr>{rows}</table>"
             if rows else '<p class="muted">No webhooks received yet.</p>')
    return (f'<div class="card" style="margin-top:14px"><h3>Razorpay webhooks</h3>{table}'
            '<p class="muted">Run <span class="mono">closebook webhook</span> and point a tunnel at it: a separate '
            'server that accepts only signed Razorpay events (RAZORPAY_WEBHOOK_SECRET in .env) and serves nothing '
            'else, so the books are never exposed. Captured payments, refunds, settlements and payment-link status '
            'arrive as they happen; repeats are ignored.</p></div>')


def page_pack(app: App, q: dict) -> str:
    out = app.store.root / "pack"
    files = sorted(out.glob("*")) if out.exists() else []
    links = "".join(f'<li><a href="/pack/{quote(f.name)}">{esc(f.name)}</a></li>' for f in files)
    summary = (out / "summary.md").read_text(encoding="utf-8") if (out / "summary.md").exists() else ""
    since = '<label class="muted">Tally vouchers from <input type="date" name="tally_from"></label>'
    return (f'<div class="card"><h3>CA pack</h3>{_form("/pack", {}, "Build the pack now", "pri", since)}'
            f'<ul>{links or "<li>not built yet</li>"}</ul><pre>{esc(summary)}</pre>'
            '<p class="muted">GSTR-1 rows are a draft: the CA confirms the INR valuation rate. Unpaid invoices are '
            'left without an INR value; Closebook never invents a rate. The Tally files import into TallyPrime '
            '(Import → Masters for tally_masters.xml if the ledgers are new, then Import → Transactions for '
            'tally_vouchers.xml); review tally_daybook.csv first. Ledger names can be changed under "tally" in data/config.json. '
            'Tally does not de-duplicate, so after the first import set "Tally vouchers from" to the day after the '
            'last one.</p></div>')


def page_log(app: App, q: dict) -> str:
    rows = []
    active = app.store.active_decisions()
    by_id = {d.id: d for d in app.store.decisions() if d.id}
    for d in reversed(app.store.decisions()):
        what = d.payment_id or f"{d.code} {d.subject}"
        undo = ""
        if d.kind == "undo":
            t = by_id.get(d.target)
            what = f"withdrew {t.kind} on {t.payment_id or t.subject}" if t else what
        elif d in active:
            undo = _form("/resolve", {"kind": "undo", "payment_id": d.payment_id, "code": d.code,
                                      "subject": d.subject, "target": d.id}, "Undo")
        else:
            undo = '<span class="muted">withdrawn</span>'
        rows.append(f"<tr><td>{esc(d.at)}</td><td>{esc(d.kind)}</td><td>{esc(what)}</td>"
                    f"<td>{esc(', '.join(d.invoices))}</td><td>{esc(d.note)}</td><td>{undo}</td></tr>")
    if not rows:
        return '<div class="card empty">No decisions yet. Links, sign-offs and approvals you make appear here, with undo.</div>'
    return ('<div class="card"><h3>Decisions</h3><table><tr><th>When (UTC)</th><th>Decision</th><th>On</th>'
            "<th>Invoices</th><th>Note</th><th></th></tr>" + "".join(rows) + "</table></div>")


# --- collections, the month close, and controls ---------------------------------------------

STAGE_TONE = {"courtesy": "grey", "reminder": "blue", "follow-up": "amber", "final": "red", "escalate": "red"}


def page_collect(app: App, q: dict) -> str:
    from .adbank import due_soon, letter
    from .collect import schedule
    b, r = app.books_close()
    dec = app.store.active_decisions()
    items = app.memo("schedule", lambda b, r: schedule(b, r, b.log))
    letters = {i.number: (i, amt, d) for i, amt, d in due_soon(b, r)}
    cfg = app.store.config()
    today = [x for x in items if x.action_on <= b.as_of]
    later = [x for x in items if x.action_on > b.as_of]

    def card(x) -> str:
        did = f"c-{abs(hash(x.invoice))}"
        acts = []
        body = ""
        if x.stage == "escalate" and x.invoice in letters:
            i, amt, d = letters[x.invoice]
            body = (f'<p class="to">To <b>your AD bank</b> · extension request · fill in the bracketed parts</p>'
                    f'<pre id="{did}">{esc(letter(b, r, i, amt, d, cfg, dec))}</pre>')
            acts.append(f'<button type="button" data-copy="{did}">Copy letter</button>')
        elif x.body:
            body = f'<p class="to">To <b>{esc(x.to)}</b> · {esc(x.subject)}</p><pre id="{did}">{esc(x.body)}</pre>'
            acts.append(f'<button type="button" data-copy="{did}">Copy</button>')
        acts.append(_form("/resolve", {"kind": "sent", "code": x.stage, "subject": x.invoice},
                          "Mark letter sent" if x.stage == "escalate" else f"Mark {x.stage} sent", "ok"))
        acts.append(_form("/resolve", {"kind": "promise", "subject": x.invoice}, "Record promise", "",
                          '<input type="date" name="note" required>'))
        if x.stage != "escalate" and x.invoice not in b.pay_links:
            acts.append(_form("/chase", {"invoice": x.invoice}, "Create payment link"))
        meta = (f"{esc(fmt(x.currency, x.open))} open · due by habit {x.due:%d %b %Y}"
                + (f" · {x.days_late} days late" if x.days_late > 0 else f" · due in {-x.days_late} days")
                + (f" · last: {esc(x.last_sent)}" if x.last_sent else "")
                + (f" · promised {x.promise:%d %b %Y}" if x.promise else ""))
        return (f'<details class="item"><summary>{_pill(x.stage, STAGE_TONE[x.stage])} <b>{esc(x.invoice)}</b> '
                f'<span class="sub">· {esc(x.client)} · {meta}</span><br><span class="muted">Next: {esc(x.action)}'
                f'{"" if x.action_on <= b.as_of else " on " + format(x.action_on, "%d %b %Y")}</span></summary>'
                f'{body}{"".join(acts)}</details>')
    out = [f'<div class="grid g4">'
           + "".join(f'<div class="card kpi"><b>{n}</b><div class="sub">{esc(t)}</div></div>' for n, t in [
               (len(today), "actions due today"), (sum(1 for x in items if x.stage == "escalate"), "FEMA escalations"),
               (sum(1 for x in items if x.promise and x.promise >= b.as_of), "promises pending"),
               (len(later), "scheduled later")]) + "</div>"]
    out.append(f'<h3 style="margin:18px 0 6px">Today <span class="muted">({len(today)})</span></h3>')
    try:
        page = max(1, int(q.get("p", "1")))
    except ValueError:
        page = 1
    pages = max(1, -(-len(today) // QUEUE_PAGE))
    page = min(page, pages)
    out += [card(x) for x in today[(page - 1) * QUEUE_PAGE: page * QUEUE_PAGE]] or \
        ['<div class="card empty">Nothing to chase today.</div>']
    if pages > 1:
        base = "/?tab=collect"
        nav = []
        if page > 1:
            nav.append(f'<a class="chip" href="{base}&amp;p={page - 1}">← previous</a>')
        nav.append(f'<span class="muted">page {page} of {pages} · {len(today)} due today</span>')
        if page < pages:
            nav.append(f'<a class="chip" href="{base}&amp;p={page + 1}">next →</a>')
        out.append('<div style="margin:10px 0">' + " ".join(nav) + "</div>")
    if later:
        out.append(f'<h3 style="margin:18px 0 6px">Coming up <span class="muted">({len(later)})</span></h3>')
        out += [card(x) for x in later[:60]]
    out.append('<p class="muted">The schedule starts from each client\'s own payment habit: a courtesy note before '
               'the due date, a reminder after it, a follow-up at two weeks, a final notice at a month; anything '
               'near its FEMA date becomes an AD-bank letter instead. "Mark sent" moves an invoice to its next '
               'stage; a promise pauses it until the date passes. Nothing is sent from here.</p>')
    return "".join(out)


def _delta(now, before, money=True) -> str:
    from .period import change
    c = change(Decimal(str(now)), Decimal(str(before)))
    if c is None:
        return '<span class="muted">no previous month</span>'
    tone = "green" if c >= 0 else "red"
    return _pill(f"{'+' if c >= 0 else ''}{c}% vs last month", tone)


def page_close(app: App, q: dict) -> str:
    from .period import bounds, checklist, locked_months, months, previous, view
    b, r = app.books_close()
    ms = months(b)
    if not ms:
        return '<div class="card empty">No invoices or payments yet. Add them on the <a href="/?tab=data">Data</a> tab.</div>'
    m = q.get("m") if q.get("m") in ms else ms[-1]
    dec = app.store.active_decisions()
    locked = locked_months(dec)
    chips = "".join(f'<a class="chip{" on" if x == m else ""}" href="/?tab=close&amp;m={x}">{x}'
                    f'{" 🔒" if x in locked else ""}</a>' for x in ms[-12:])
    v, pv = view(b, r, m), view(b, r, previous(m))
    inv_txt = ", ".join(fmt(c, a) for c, a in v.invoiced.items()) or "none"
    cards = f"""<div class="grid g4" style="margin-top:6px">
 <div class="card kpi"><h3>Invoices issued</h3><b>{v.issued}</b><div class="sub">{esc(inv_txt)}</div>
   <div class="sub">{_delta(v.issued, pv.issued)}</div></div>
 <div class="card kpi"><h3>Received, matched</h3><b>₹{esc(group_in(v.received_inr))}</b>
   <div class="sub">{_delta(v.received_inr, pv.received_inr)}</div></div>
 <div class="card kpi"><h3>Captured · fees</h3><b>₹{esc(group_in(v.captured_inr))}</b>
   <div class="sub">fees ₹{esc(group_in(v.fees_inr))} · {_delta(v.captured_inr, pv.captured_inr)}</div></div>
 <div class="card kpi"><h3>Month's invoices closed</h3><b>{v.closed}<small> / {v.issued}</small></b>
   <div class="sub">{v.open_items} with open items</div></div></div>"""
    checks = checklist(b, r, m, app.store.root, tuple(dec))
    done = sum(c.ok for c in checks)
    def fix(c) -> str:
        if c.ok or not c.where:
            return ""
        if c.where in GROUP_OF.values():
            return f'<a href="/?tab=queue&amp;g={c.where}">fix</a>'
        return f'<a href="/?tab={c.where}">open</a>'
    rows = "".join(f"<tr><td>{'✅' if c.ok else '⬜'}</td><td>{esc(c.title)}</td><td class='muted'>{esc(c.detail)}</td>"
                   f"<td>{fix(c)}</td></tr>" for c in checks)
    start, end = bounds(m)
    if m in locked:
        lock = (f'<p>{_pill("locked", "red")} New links, sign-offs and exclusions touching {m} are refused.</p>'
                + _form("/resolve", {"kind": "undo", "subject": m,
                                     "target": next((d.id for d in dec if d.kind == "lock" and d.subject == m), "")},
                        "Unlock"))
    else:
        lock = _form("/resolve", {"kind": "lock", "subject": m}, f"Lock {m}", "pri")
    signed = [d for d in dec if d.kind == "signoff" and d.subject == m]
    sign = (f'<p class="muted">Signed off by {esc(signed[-1].note)} on {esc(signed[-1].at[:10])}.</p>' if signed else
            _form("/resolve", {"kind": "signoff", "subject": m}, "Record CA sign-off", "ok",
                  '<input name="note" placeholder="CA name" required size="18">'))
    return (f'<div class="chips">{chips}</div><h2 style="margin:6px 0">{start:%B %Y}</h2>{cards}'
            f'<div class="grid g2" style="margin-top:14px"><div class="card"><h3>Close checklist · {done} of '
            f'{len(checks)}</h3><table>{rows}</table></div><div class="card"><h3>Lock and sign off</h3>{lock}{sign}'
            '<p class="muted">Locking a month keeps it the way it was signed off. Unlocking is an undo, kept in the '
            'Log. Build the CA pack after the last change, so its date covers the month end.</p></div></div>')


def page_controls(app: App, q: dict) -> str:
    from .audit import run
    from .fx import report
    from .refund import build as refund_build
    b, r = app.books_close()
    cfg = app.store.config()
    a = app.memo("audit", lambda b, r: run(b, r, b.config.get("razorpay_contract")))
    try:
        rs = date.fromisoformat(q["from"]) if q.get("from") else None
        re_ = date.fromisoformat(q["to"]) if q.get("to") else None
    except ValueError:
        rs = re_ = None
    rf = refund_build(b, r, rs, re_, cfg)
    fx = report(b, r, rf.end, rf.start)          # the same period as the refund statement below
    out = []
    # FX
    if fx.realised or fx.open:
        cur_rows = "".join(f"<tr><td>{esc(c)}</td><td>{esc(inr(v['gain']))}</td><td>{esc(inr(v['market']))}</td>"
                           f"<td>{esc(inr(v['markup']))}</td></tr>" for c, v in sorted(fx.by_currency().items()))
        top = sorted(fx.realised, key=lambda x: x.gain)[:8]
        top_rows = "".join(f"<tr><td>{esc(x.invoice)}</td><td>{esc(x.client)}</td><td>{esc(fmt(x.currency, x.amount))}</td>"
                           f"<td>{x.booked_rate} → {x.applied_rate}</td><td>{esc(inr(x.gain))}</td></tr>" for x in top)
        tone = "green" if fx.gain >= 0 else "red"
        out.append(f"""<div class="card"><h3>Foreign exchange on invoices realised {rf.start:%d %b %Y} to {rf.end:%d %b %Y}</h3>
<div class="grid g4"><div class="kpi"><b>{_pill(('gain ' if fx.gain >= 0 else 'loss ') + inr(abs(fx.gain)), tone)}</b>
<div class="sub">realised against the reference rate on each invoice date</div></div>
<div class="kpi"><b>{esc(inr(fx.total('market')))}</b><div class="sub">from the currency moving while clients paid</div></div>
<div class="kpi"><b>{esc(inr(fx.total('markup')))}</b><div class="sub">Razorpay's conversion against the reference</div></div>
<div class="kpi"><b>{esc(inr(fx.receivable_inr))}</b><div class="sub">still owed, at today's reference rate
(unrealised {esc(inr(fx.unrealised))})</div></div></div>
<div class="grid g2" style="margin-top:10px;align-items:start"><table><tr><th>Currency</th><th>Gain/loss</th><th>Market</th><th>Razorpay</th></tr>{cur_rows}</table>
<table class="tight"><tr><th>Largest losses</th><th>Client</th><th>Amount</th><th>Rate booked → got</th><th>INR</th></tr>{top_rows}</table></div>
<p class="muted">Reference rates: {esc(fx.source or 'none')}. {len(fx.no_rate)} part(s) had no rate within a week and are
left out, not estimated. Per invoice: fx_gain_loss.csv and receivables_inr.csv in the CA pack.</p></div>""")
    else:
        out.append('<div class="card"><h3>Foreign exchange</h3><p class="muted">Add reference rates (Date, Currency, '
                   'Rate in INR) on the <a href="/?tab=data">Data</a> tab, for example the RBI / FBIL reference rates, '
                   'to see FX gain or loss and receivables in rupees.</p></div>')
    # audit
    find_rows = "".join(f"<tr><td>{_pill(f.kind.replace('_', ' '), 'red' if f.inr else 'amber')}</td><td>{esc(f.payment_id)}</td>"
                        f"<td>{'₹' + esc(group_in(f.inr)) if f.inr else '—'}</td><td class='muted'>{esc(f.detail)}</td></tr>"
                        for f in a.findings[:40])
    eff = " · ".join(f"{k} {v}%" for k, v in a.effective.items())
    contract = cfg.get("razorpay_contract") or {}
    out.append(f"""<div class="card" style="margin-top:14px"><h3>Razorpay audit</h3>
<div class="grid g4"><div class="kpi"><b>{esc(inr(a.total('overcharge') + a.total('above_usual')))}</b>
<div class="sub">fees above {'the agreed rate' if contract else 'your usual rate'}, with GST ({a.count('overcharge') + a.count('above_usual')} payments)</div></div>
<div class="kpi"><b>{('' if a.fx_markup_pct is None else str(a.fx_markup_pct) + '%')}</b><div class="sub">average FX markup against the
reference ({esc(inr(-a.fx_markup_inr))})</div></div>
<div class="kpi"><b>{a.count('late_settlement')}</b><div class="sub">late settlements · usually {esc(' / '.join(f'{k} {v} days' for k, v in a.settlement_days.items()))}</div></div>
<div class="kpi"><b>{esc(eff or '—')}</b><div class="sub">effective fee before GST{(' · agreed ' + esc(', '.join(f'{k.split("_")[0]} {v}%' for k, v in contract.items() if k.endswith('_pct')))) if contract else ''}</div></div></div>
{('<table style="margin-top:10px"><tr><th>Finding</th><th>Payment</th><th>At stake</th><th>Detail</th></tr>' + find_rows + '</table>') if find_rows else '<p class="muted">Nothing found.</p>'}
<p class="muted">Set your pricing under "razorpay_contract" in data/config.json (international_pct, domestic_pct,
settlement_days). Every row is evidence to raise with Razorpay; razorpay_audit.csv in the CA pack has all of them.</p></div>""")
    # refund
    q_rows = "".join(f"<tr><td>{esc(x.invoice)}</td><td>{x.invoice_date:%d %b %Y}</td><td>{esc(x.client)}</td>"
                     f"<td>{esc(fmt(x.currency, x.amount))}</td><td>{esc(inr(x.inr))}</td><td>{esc(x.fira_no)}</td>"
                     f"<td>{x.file_by:%d %b %Y}</td></tr>" for x in rf.rows[:40])
    held = "".join(f"<li>{esc(n)}: {esc(why)}</li>" for n, why in rf.held[:20])
    amt = (inr(rf.amount) if rf.amount is not None else "—")
    out.append(f"""<div class="card" style="margin-top:14px"><h3>GST refund of ITC on exports under LUT · {rf.start:%d %b %Y} to {rf.end:%d %b %Y}</h3>
<form class="inline" method="get"><input type="hidden" name="tab" value="controls">From <input type="date" name="from" value="{rf.start}">
to <input type="date" name="to" value="{rf.end}"><button {'disabled title="' + STATIC_TIP + '"' if STATIC else ''}>Show</button></form>
<div class="grid g4" style="margin-top:8px"><div class="kpi"><b>{len(rf.rows)}</b><div class="sub">eligible invoices (Statement 3)</div></div>
<div class="kpi"><b>{esc(inr(rf.turnover))}</b><div class="sub">turnover of zero-rated supply (received in the period)</div></div>
<div class="kpi"><b>{esc(amt)}</b><div class="sub">refund, Statement 3A: turnover × Net ITC ÷ Adjusted total turnover</div></div>
<div class="kpi"><b>{len(rf.held)}</b><div class="sub">held back until fixed</div></div></div>
{('<table style="margin-top:10px"><tr><th>Invoice</th><th>Date</th><th>Client</th><th>Amount</th><th>INR realised</th><th>FIRC</th><th>File by</th></tr>' + q_rows + '</table>') if q_rows else ''}
{('<p><b>Held back:</b></p><ul>' + held + '</ul>') if held else ''}
<p class="muted">{'Net ITC and Adjusted total turnover come from your GST returns: enter them under "refund" in data/config.json.' if rf.amount is None else 'Net ITC ₹' + esc(group_in(rf.net_itc)) + ' and Adjusted total turnover ₹' + esc(group_in(rf.adjusted_turnover)) + ' from data/config.json.'}
A claim must be filed within two years of receiving the payment. The FIRC date shown is the payment date.
gst_refund_statement3.csv and 3a.csv in the CA pack are drafts for your CA, not a filing.</p></div>""")
    return "".join(out)


PAGES = {"overview": page_overview, "queue": page_queue, "clients": page_clients, "ask": page_ask,
         "closed": page_closed, "data": page_data, "pack": page_pack, "log": page_log,
         "collect": page_collect, "close": page_close, "controls": page_controls}


# --- server -----------------------------------------------------------------------------

def render(app: App, q: dict) -> str:
    """One full page for a query such as {"tab": "queue", "g": "chase"}. Never raises: a file
    that cannot be read is named on a page that still lets you fix it."""
    tab = q.get("tab") if q.get("tab") in PAGES else "overview"
    msg = (q.get("msg") or q.get("err", ""))[:300]
    try:
        body = PAGES[tab](app, q)
        b, r = app.books_close()
        return _layout(app, tab, body, msg, "err" in q, len(r.exceptions))
    except ImportError_ as e:
        return _layout(app, "data", page_data_safe(app), f"A data file failed to import: {e}", True)
    except Exception as e:  # noqa: BLE001 - a damaged file must not take every page down
        import traceback
        traceback.print_exc()
        return _layout(app, "data", page_data_safe(app),
                       f"A file in the data folder could not be read ({type(e).__name__}: {str(e)[:200]}). "
                       "Replace or fix it; a copy of earlier invoices is kept in previous/.", True)


CSP = ("default-src 'self'; style-src 'unsafe-inline'; script-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'")
DRAIN_LIMIT = 64 * 1024 * 1024    # read and discard an oversized upload up to this, so the browser sees the reply


class FormError(ValueError):
    pass


def _field(f: dict, key: str, default: str = "") -> str:
    v = f.get(key, default)
    if not isinstance(v, str):
        raise FormError(f"the field '{key}' was sent as a file")
    return v


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _Server6(_Server):
    import socket as _socket
    address_family = _socket.AF_INET6


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _back(self, tab, msg="", err=False, extra_q="", anchor=""):
            q = f"/?tab={tab}" + (f"&{'err' if err else 'msg'}={quote(msg[:300])}" if msg else "") + extra_q
            self._send(303, "", extra={"Location": q + (f"#{anchor}" if anchor else "")})

        def _host_ok(self) -> bool:
            """Refuse a request whose Host is not this machine: a DNS-rebinding page would otherwise
            read the books and use the per-run token. The public demo (any host) holds no real data."""
            if app.public_demo:
                return True
            host = (self.headers.get("Host") or "").lower()
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            port = host[len(name) + 1:] if len(host) > len(name) else ""
            return name in ("127.0.0.1", "localhost", "[::1]") and port in ("", str(self.server.server_address[1]))

        def do_GET(self):
            if not self._host_ok():
                return self._send(421, "wrong host", "text/plain")
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/":
                self._send(200, render(app, q))
            elif u.path == "/app.js":
                self._send(200, JS, "text/javascript; charset=utf-8")
            elif u.path.startswith("/pack/"):
                name = Path(u.path[len("/pack/"):]).name
                f = app.store.root / "pack" / name
                if name and f.is_file():
                    ctype = {".csv": "text/csv; charset=utf-8", ".xml": "application/xml"}.get(
                        f.suffix, "text/plain; charset=utf-8")
                    self._send(200, f.read_bytes(), ctype, {"Content-Disposition": f'attachment; filename="{name}"'})
                else:
                    self._send(404, "not found", "text/plain")
            elif u.path == "/healthz":
                try:                         # healthy only if the books can actually be closed
                    app.books_close()
                    self._send(200, "ok", "text/plain")
                except Exception:  # noqa: BLE001
                    self._send(503, "the data folder cannot be read", "text/plain")
            else:
                self._send(404, "not found", "text/plain")

        def _read_form(self) -> dict:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0:
                raise FormError("bad request length")
            if n > MAX_UPLOAD:
                left = min(n, DRAIN_LIMIT)
                while left > 0:              # read it away, so the browser shows the message, not a reset
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    left -= len(chunk)
                if n > DRAIN_LIMIT:
                    self.close_connection = True
                raise FormError("upload too large (5 MB limit)")
            raw = self.rfile.read(n)
            ctype = self.headers.get("Content-Type", "")
            if ctype.startswith("multipart/form-data"):
                msg = BytesParser(policy=email_policy).parsebytes(
                    b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
                out = {}
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    payload = part.get_payload(decode=True) or b""
                    out[name] = (part.get_filename(), payload) if part.get_filename() else \
                        payload.decode("utf-8", errors="replace")
                return out
            return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True).items()}

        def do_POST(self):
            if not self._host_ok():
                return self._send(421, "wrong host", "text/plain")
            try:
                f = self._read_form()
            except FormError as e:
                return self._back("data", str(e), True)
            if not isinstance(f.get("token"), str) or not secrets.compare_digest(f["token"], TOKEN):
                return self._send(403, "bad token", "text/plain")
            try:
                return self._post(f)
            except FormError as e:
                return self._back("data", str(e), True)
            except TimeoutError:
                return self._back("data", "Another Closebook window or sync is writing the same files; "
                                  "try again in a moment.", True)
            except ImportError_ as e:
                return self._back("data", f"{e}", True)
            except KeyError as e:
                return self._back("data", f"A required field is missing: {e}", True)
            except ValueError as e:
                return self._back("data", f"That did not work: {e}", True)
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "SyncError":
                    return self._back("data", str(e), True)
                import traceback
                traceback.print_exc()
                return self._back("data", f"Something went wrong ({type(e).__name__}); nothing was changed "
                                  "that you did not see confirmed.", True)

        def _post(self, f: dict):
            s = app.store
            if self.path == "/resolve":
                kind = _field(f, "kind")
                if kind not in ("link", "link_fx", "not_revenue", "accept", "approved", "dismissed", "undo",
                                "lock", "signoff", "sent", "promise"):
                    return self._send(400, "unknown decision", "text/plain")
                inv = tuple(x.strip() for x in _field(f, "invoices").split(",") if x.strip())
                if kind in ("link", "link_fx") and not inv:
                    return self._send(400, "pick an invoice", "text/plain")
                d = Decision(kind, payment_id=_field(f, "payment_id"), invoices=inv, code=_field(f, "code"),
                             subject=_field(f, "subject"), note=_field(f, "note")[:300], by="web",
                             target=_field(f, "target"))
                if kind in ("sent", "promise"):
                    import re as _re
                    if d.subject not in {i.number for i in s.invoices()}:
                        return self._back("collect", f"No invoice {d.subject}", True)
                    if kind == "sent" and d.code not in ("courtesy", "reminder", "follow-up", "final", "escalate"):
                        return self._send(400, "unknown stage", "text/plain")
                    if kind == "promise":
                        try:
                            date.fromisoformat(d.note.strip())
                        except ValueError:
                            return self._back("collect", "Pick the promised date", True)
                    s.record(d)
                    return self._back("collect", f"Recorded: {kind} on {d.subject}")
                if kind in ("lock", "signoff"):
                    import re as _re
                    if not _re.fullmatch(r"\d{4}-\d{2}", d.subject):
                        return self._send(400, "pick a month", "text/plain")
                    if kind == "signoff" and not d.note.strip():
                        return self._back("close", "Enter who signed off", True, extra_q=f"&m={d.subject}")
                    # Recorded either way (the CA may sign off with known open items), but said out loud.
                    from .period import checklist
                    b0, r0 = app.books_close()
                    try:
                        open_checks = [c.title for c in checklist(b0, r0, d.subject, s.root,
                                                                  tuple(s.active_decisions()))
                                       if not c.ok and c.key != "signoff"]
                    except ValueError:
                        open_checks = []
                    s.record(d)
                    msg = f"{d.subject}: {'locked' if kind == 'lock' else 'signed off'}"
                    if open_checks:
                        msg += f", with {len(open_checks)} checklist item(s) still open: " + "; ".join(open_checks)
                    return self._back("close", msg, bool(open_checks), extra_q=f"&m={d.subject}")
                if kind in ("link", "link_fx"):
                    problem = s.check_link(d.payment_id, d.invoices, cross_currency=kind == "link_fx")
                    if problem:
                        return self._back("queue", problem, True)
                if kind in ("link", "link_fx", "not_revenue", "accept", "undo"):
                    from .period import touches_locked, undo_touches_locked
                    b0, r0 = app.books_close()
                    live = s.active_decisions()
                    if kind == "undo":
                        target = next((x for x in live if x.id == d.target), None) if d.target else next(
                            (x for x in reversed(live) if (x.payment_id, x.code, x.subject) ==
                             (d.payment_id, d.code, d.subject)), None)
                        m = undo_touches_locked(b0, live, target, r0)
                    else:
                        m = touches_locked(b0, live, d.payment_id, d.invoices, d.subject, r0)
                    if m:
                        return self._back("queue", f"{m} is locked: unlock it on the Close tab to change it", True)
                s.record(d)
                if kind == "undo":
                    import re as _re
                    if _re.fullmatch(r"\d{4}-\d{2}", d.subject or ""):
                        return self._back("close", f"{d.subject} unlocked", extra_q=f"&m={d.subject}")
                    return self._back("log", "Withdrawn")
                where = d.payment_id or d.subject
                return self._back("queue", f"Recorded: {kind.replace('_', ' ')} on {where}",
                                  extra_q=f"&q={quote(where)}" if kind != "link" else "")
            if self.path == "/upload":
                fn, data = f.get("file") or ("", b"")
                if not isinstance(data, bytes):
                    raise FormError("no file was attached")
                kind = _field(f, "kind")
                before = len(s.invoices()) if kind == "invoices" and (s.root / "invoices.csv").exists() else None
                dest = s.save_upload(kind, fn or "upload.csv", data)
                if kind == "invoices":
                    now = len(s.invoices())
                    return self._back("data", f"Imported {now} invoices from {fn or 'the file'}"
                                      + (f"; they replace the previous {before}, which are kept in previous/"
                                         if before is not None else ""))
                return self._back("data", f"Imported {dest.name}")
            if self.path == "/lut":
                arn = _field(f, "arn").strip()
                if not arn:
                    raise FormError("the LUT needs its ARN")
                s.add_lut(arn, date.fromisoformat(_field(f, "start")), date.fromisoformat(_field(f, "end")))
                return self._back("data", f"LUT {arn} added")
            if self.path == "/sync":
                if app.demo:
                    return self._back("data", "Sync is off in the demo", True)
                from .sync import http_getter, keys_from_env, sync
                kid, sec = keys_from_env(app.env_root)
                added = sync(s.root / "razorpay", http_getter(kid, sec),
                             date.fromisoformat(_field(f, "start")), date.fromisoformat(_field(f, "end")),
                             log=lambda *_: None)
                from .chase import http_caller, refresh
                moved = refresh(s.root, http_caller(kid, sec))
                return self._back("data", "Synced: " + ", ".join(f"{k} +{v}" for k, v in added.items())
                                  + f", payment links updated {moved}")
            if self.path in ("/chase", "/chase/cancel"):
                from .analytics import open_amounts
                from .chase import ChaseError, cancel, create
                n = _field(f, "invoice")
                try:
                    call, kid = app.link_caller()
                    if self.path == "/chase/cancel":
                        l = cancel(s.root, n, call)
                        return self._back("queue", f"Payment link for {l.invoice} cancelled", extra_q=f"&q={quote(n)}")
                    b, r = app.books_close()
                    inv = next((i for i in b.invoices if i.number == n), None)
                    if inv is None:
                        return self._send(400, "unknown invoice", "text/plain")
                    l, new = create(s.root, inv, open_amounts(b, r).get(n, 0), call, kid,
                                    bool(s.config().get("allow_live_links")))
                except ChaseError as e:
                    return self._back("queue", str(e), True, extra_q=f"&q={quote(n)}")
                what = ("already existed; reused" if not new else
                        "simulated (demo)" if l.simulated else "created at Razorpay")
                return self._back("queue", f"Payment link for {n} {what}: {l.url}", extra_q=f"&q={quote(n)}")
            if self.path == "/pack":
                from .pack import build
                tf = _field(f, "tally_from").strip()
                build(s.books(as_of=app.as_of), s.root / "pack", tally_ledgers=s.config().get("tally"),
                      tally_from=date.fromisoformat(tf) if tf else None, config=s.config(),
                      decisions=s.active_decisions())
                return self._back("pack", "Pack built")
            self._send(404, "not found", "text/plain")

        def log_message(self, *a):
            pass
    return H


def page_data_safe(app: App) -> str:
    """The Data tab when a stored file no longer imports: just the upload forms."""
    return ('<div class="card"><h3>Files</h3>' + _upload("invoices", "invoices CSV") + "<br>"
            + _upload("bank", "bank statement CSV") + "<br>" + _upload("fira", "e-FIRA CSV")
            + f'<p class="muted">Fix or replace the file in {esc(str(app.store.root))}.</p></div>')


def serve(data, host: str = "127.0.0.1", port: int = 8765, demo: bool = False, env_root: Path = Path(".")) -> None:
    if host not in ("127.0.0.1", "localhost", "::1") and not demo:
        print("Not on localhost: serving the demo only, never real books or keys.")
        demo = True
    app = App(data, demo=demo, env_root=env_root)
    app.public_demo = host not in ("127.0.0.1", "localhost", "::1")
    if app.public_demo:
        app.model = None          # never spend your model key on strangers' clicks
    print(f"Closebook on http://{host}:{port}  ({'demo' if demo else app.store.root}; "
          f"{'AI on' if app.model else 'AI off: templates and keyword matching'})")
    try:
        (_Server6 if ":" in host else _Server)((host, port), make_handler(app)).serve_forever()
    finally:
        if app.tmp:
            shutil.rmtree(app.tmp, ignore_errors=True)


def main() -> None:  # python -m closebook.web
    import argparse
    import os
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
    a = ap.parse_args()
    serve(Path(a.data), a.host, a.port, a.demo)


if __name__ == "__main__":
    main()
