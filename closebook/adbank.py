"""The letter to your AD bank asking to extend the FEMA realisation period, drafted from the books.

For every export invoice still unpaid whose realisation date is past or within
LETTER_DAYS, a letter with what the bank needs to see: the invoice, the client and
country, the amount outstanding, the date it was due under the dated FEMA table,
and the steps taken to recover it (reminders marked sent in Collections, a payment
link, a promised date). The reason for the delay is yours to write, so it is left
as a bracketed blank, as are the period asked for and the signature.

Figures come from the books; nothing here is a model's. Not legal advice: the AD
bank decides, and your CA may want to read it first.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from .models import Books, CloseResult, Code, fmt
from .rules import realisation_due

LETTER_DAYS = 60


def due_soon(books: Books, res: CloseResult) -> list[tuple]:
    from .analytics import open_amounts
    opened = open_amounts(books, res)
    review = {e.subject for e in res.exceptions if e.code == Code.NEEDS_REVIEW}
    out = []
    for i in sorted(books.invoices, key=lambda i: (i.issue_date, i.number)):
        amt = opened.get(i.number)
        if not amt or not i.is_export or i.number in review:
            continue
        d = realisation_due(i.issue_date, i.currency)
        if (d.due - books.as_of).days <= LETTER_DAYS:
            out.append((i, amt, d))
    return out


def letter(books: Books, res: CloseResult, inv, amt: Decimal, due, config: dict, decisions=()) -> str:
    cfg = config or {}
    paid = amt < inv.amount
    def day(iso: str) -> str:
        try:
            return f"{date.fromisoformat(iso[:10]):%d %B %Y}"
        except ValueError:
            return iso[:10]
    words = {"courtesy": "an invoice reminder", "reminder": "a payment reminder", "follow-up": "a follow-up",
             "final": "a final notice"}
    steps = []
    for d in decisions:
        if d.kind == "sent" and d.subject == inv.number and d.code in words:
            steps.append(f"sent {words[d.code]} on {day(d.at)}")
        if d.kind == "promise" and d.subject == inv.number:
            steps.append(f"obtained a promise to pay by {day(d.note)}")
    if inv.number in books.pay_links:
        steps.append("created a payment link for the amount outstanding [say whether and when it was sent]")
    blocked = [a for a in books.attempts if a.invoice_ref == inv.number]
    if blocked:
        steps.append(f"seen {len(blocked)} payment attempt(s) by the client refused by the payment gateway "
                     f"({blocked[-1].error_reason})")
    when = "was due" if due.due < books.as_of else "falls due"
    body = [
        f"To: The Manager, {cfg.get('ad_bank') or '[AD bank and branch]'}",
        f"From: {cfg.get('business') or '[exporter name]'}"
        + (f", GSTIN {cfg['gstin']}" if cfg.get("gstin") else "")
        + (f", IEC {cfg['iec']}" if cfg.get("iec") else ""),
        f"Date: {books.as_of:%d %B %Y}",
        "",
        f"Subject: Request to extend the period of realisation of export proceeds, invoice {inv.number}",
        "",
        "Dear Sir or Madam,",
        "",
        f"We exported services to {inv.client} ({inv.country}) under invoice {inv.number} dated "
        f"{inv.issue_date:%d %B %Y}, for {fmt(inv.currency, inv.amount)}."
        + (f" Of this, {fmt(inv.currency, inv.amount - amt)} has been realised." if paid else ""),
        f"{fmt(inv.currency, amt)} remains outstanding. Under the realisation period that applies to this "
        f"invoice ({due.cite()}), realisation {when} on {due.due:%d %B %Y}.",
        "",
        "The delay is because [state the reason: for example, a dispute on deliverables, the client's payment "
        "cycle, or the payment gateway refusing international payments].",
        "",
        "To recover the amount we have " + (", ".join(steps) if steps else "[list the steps taken]") + ".",
        "",
        "We request an extension of the realisation period by [period requested] up to [date]. [Confirm that the "
        "amount will be realised in full in foreign exchange, or state any part to be written off or set off, "
        "with the reason.] Copies of the invoice, our correspondence with the client and the payment records are "
        "enclosed.",
        "",
        "Yours faithfully,",
        "[Authorised signatory, name and designation]",
    ]
    return "\n".join(body)


def all_letters(books: Books, res: CloseResult, config: dict, decisions=()) -> list[tuple[str, str]]:
    return [(i.number, letter(books, res, i, amt, d, config, decisions)) for i, amt, d in due_soon(books, res)]
