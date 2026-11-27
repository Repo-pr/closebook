"""Collections: who to chase today, with what, and what they promised.

Every open invoice (unpaid, or the balance of a part payment) is placed on a
schedule that starts from the client's own habit, not a fixed term:

    due         invoice date + the client's usual days to pay (forecast.habits),
                or 30 days while there is too little history
    stage       courtesy   not due yet: the invoice summary, with a payment link if made
                reminder   1-13 days past due
                follow-up  14-29 days past due
                final      30 days or more past due
                escalate   FEMA realisation is due within 60 days, or past: an internal
                           note and the AD-bank extension letter (adbank.py), not a client message
    sent        "Mark sent" records the stage (decisions.jsonl); the next stage comes up on
                its own date, so nobody gets the same reminder twice
    promise     a promised date pauses chasing until it passes; a broken promise brings the
                invoice back as a follow-up the next day

Each message is a template behind the same number guard as the queue's drafts.
Nothing is sent from here: a person copies, sends, and clicks "Mark sent".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from .draft import Ledger, check, render, safe_name
from .models import Books, CloseResult, Code, fmt
from .rules import realisation_due

STAGES = [("courtesy", None), ("reminder", 1), ("follow-up", 14), ("final", 30)]
ESCALATE_DAYS = 60
COURTESY_DAYS = 3
RANK = {n: k for k, (n, _) in enumerate(STAGES)}


@dataclass(frozen=True)
class Item:
    invoice: str
    client: str
    currency: str
    open: Decimal
    due: date
    days_late: int
    stage: str
    action_on: date
    action: str
    last_sent: str          # "reminder on 12 Nov 2026" or ""
    promise: Optional[date]
    to: str
    subject: str
    body: str
    fema_due: Optional[date]

    @property
    def today(self) -> bool:
        return self.action_on <= self._as_of

    _as_of: date = date.min


def _stage_for(days_late: int) -> str:
    name = "courtesy"
    for n, start in STAGES[1:]:
        if days_late >= start:
            name = n
    return name


def _start_of(stage: str) -> int:
    return dict(STAGES).get(stage) or 0


def _message(stage: str, inv, open_amt: Decimal, link: str) -> tuple[str, str, str]:
    L = Ledger()
    c = safe_name(inv.client)
    L.identifiers.update({inv.number, c})
    a = L.add("amount open", fmt(inv.currency, open_amt))
    d = L.add("invoice date", f"{inv.issue_date:%d %b %Y}")
    pay = ""
    if link:
        k = L.add("payment link", link)
        pay = f"\n\nYou can pay securely here: {{{{{k}}}}}"
    if stage == "courtesy":
        subj, body = (f"Invoice {inv.number}",
                      f"Hello {c},\n\nFor your records: invoice {inv.number}, dated {{{{{d}}}}}, for {{{{{a}}}}}. "
                      f"No action is needed if payment is already scheduled.{pay}\n\nThank you.")
    elif stage == "reminder":
        subj, body = (f"Payment reminder: invoice {inv.number}",
                      f"Hello {c},\n\nA gentle reminder that invoice {inv.number}, dated {{{{{d}}}}}, has "
                      f"{{{{{a}}}}} open. If it has been paid, could you share the payment reference so we can "
                      f"match it?{pay}\n\nThank you.")
    elif stage == "follow-up":
        subj, body = (f"Following up: invoice {inv.number}",
                      f"Hello {c},\n\nFollowing up on invoice {inv.number}, dated {{{{{d}}}}}: {{{{{a}}}}} is "
                      "still open. Could you let us know when we can expect payment, or whether anything on the "
                      f"invoice needs our attention?{pay}\n\nThank you.")
    else:
        subj, body = (f"Overdue invoice {inv.number}",
                      f"Hello {c},\n\nInvoice {inv.number}, dated {{{{{d}}}}}, has {{{{{a}}}}} outstanding and "
                      "is now well past due. Please arrange payment, or tell us of any issue that is holding it "
                      f"up, so we can resolve it together.{pay}\n\nThank you.")
    v = check(body, L)
    if v:     # only an unusual name can cause this: send a plain note to yourself instead
        return "you", subj, (f"Write to {inv.client} about invoice {inv.number} ({fmt(inv.currency, open_amt)} open); "
                             "Closebook could not word it safely.")
    return "client", subj, render(body, L)


def schedule(books: Books, res: CloseResult, decisions=()) -> list[Item]:
    from .analytics import open_amounts
    from .chase import current
    from .forecast import DEFAULT_LAG, habits
    from .reconcile import norm
    as_of = books.as_of
    opened = open_amounts(books, res)
    review = {e.subject for e in res.exceptions if e.code == Code.NEEDS_REVIEW}
    habit, overall = habits(books, res)
    links = current(books, res)
    sent: dict[str, list] = {}
    promise: dict[str, date] = {}
    for d in decisions:
        if d.kind == "sent" and d.subject:
            sent.setdefault(d.subject, []).append(d)
        elif d.kind == "promise" and d.subject:
            try:
                promise[d.subject] = date.fromisoformat(d.note.strip()[:10])
            except ValueError:
                pass
    out = []
    for i in sorted(books.invoices, key=lambda i: (i.issue_date, i.number)):
        amt = opened.get(i.number)
        if not amt or amt <= 0 or i.number in review:
            continue
        lag = (habit.get(norm(i.client)) or (overall,))[0]
        lag = DEFAULT_LAG if lag is None else lag
        due = i.issue_date + timedelta(days=lag)
        late = (as_of - due).days
        stage = _stage_for(late)
        fema = realisation_due(i.issue_date, i.currency).due if i.is_export else None
        done = [d.code for d in sent.get(i.number, [])]
        last = sent.get(i.number, [])[-1] if sent.get(i.number) else None
        last_txt = f"{last.code} on {last.at[:10]}" if last else ""
        p = promise.get(i.number)
        if fema and (fema - as_of).days <= ESCALATE_DAYS:
            letter = next((d for d in reversed(sent.get(i.number, [])) if d.code == "escalate"), None)
            if letter:
                on = date.fromisoformat(letter.at[:10])
                action, when = (f"letter sent to the AD bank on {on:%d %b %Y}: follow up with the bank",
                                on + timedelta(days=14))
            else:
                action, when = ("FEMA realisation " + ("is past due" if fema < as_of else f"is due {fema:%d %b %Y}")
                                + ": send your AD bank the extension letter (Collections tab, or adbank_letters.md "
                                  "in the CA pack)"), as_of
            out.append(Item(i.number, i.client, i.currency, amt, due, late, "escalate", when, action, last_txt, p,
                            "you", f"FEMA deadline: {i.number}", "", fema, as_of))
            continue
        if p and p < as_of and any(date.fromisoformat(d.at[:10]) > p for d in sent.get(i.number, [])):
            p = None                     # a broken promise that has been followed up: back on the schedule
        if p and p >= as_of:
            action, when = f"promised by {p:%d %b %Y}: wait", p + timedelta(days=1)
        elif p and p < as_of:
            stage = stage if _start_of(stage) >= 14 else "follow-up"
            action, when = f"the promise of {p:%d %b %Y} was not kept: follow up", as_of
        elif any(RANK.get(c, -1) >= RANK[stage] for c in done):
            # this stage, or a firmer one, has gone out: never step back to a softer message
            stage = max((c for c in done if c in RANK), key=RANK.get)
            last_on = date.fromisoformat(last.at[:10])
            nxt = STAGES[RANK[stage] + 1][0] if RANK[stage] + 1 < len(STAGES) else None
            if nxt:
                action, when = (f"{stage} sent; next: {nxt}",
                                max(due + timedelta(days=_start_of(nxt)), last_on + timedelta(days=7)))
            else:
                action, when = f"{stage} sent; call the client", last_on + timedelta(days=7)
        elif stage == "courtesy" and "courtesy" not in done:
            # a courtesy note goes a few days before the due date, not the day the invoice is raised
            action, when = "send the courtesy", max(as_of, due - timedelta(days=COURTESY_DAYS))
        else:
            action, when = f"send the {stage}", as_of
        if stage == "courtesy" and "courtesy" in done and not p:
            action, when = "courtesy sent; reminder after the due date", due + timedelta(days=1)
        to, subj, body = _message(stage, i, amt, links.get(i.number, ""))
        out.append(Item(i.number, i.client, i.currency, amt, due, late, stage, when, action, last_txt, p,
                        to, subj, body, fema, as_of))
    out.sort(key=lambda x: (x.action_on > as_of, x.stage != "escalate", -x.days_late, x.invoice))
    return out
