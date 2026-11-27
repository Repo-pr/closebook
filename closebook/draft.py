"""Drafted follow-ups for the exceptions queue, behind the number guard.

Every exception gets a draft addressed to whoever can fix it: the client, the
exporter, Razorpay support or the CA. Nothing is sent. A human approves each
draft in the web view, and the approval is logged.

How a figure gets into a draft:

    facts      code builds a ledger per exception: F1 = "USD 1,200.00", F2 = ...
    drafter    sees only each fact's LABEL ("invoice amount") and writes the
               marker {{F1}}. The template drafter is code; the optional model
               drafter is told the labels and never sees an amount or a date.
    guard      guard.py: markers must name a fact in this ledger; what is
               left may hold no digit in any script, no number word, no ratio
               and no advice. A violation refuses the whole draft.
    render     code replaces markers with the fact values.

A refused model draft is re-asked once with the violations listed, then the
template is used. The template is checked by the same guard, in tests.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional

from .guard import LEFTOVER_BRACES, MARKER, Violation, normalise, scan

from .models import Books, Code, Exception_, Invoice, Payment, fmt
from .rules import realisation_due


@dataclass
class Ledger:
    facts: dict[str, tuple[str, str]] = field(default_factory=dict)   # id -> (label, value)
    identifiers: set[str] = field(default_factory=set)               # may appear verbatim

    def add(self, label: str, value: str) -> str:
        ref = f"F{len(self.facts) + 1}"
        self.facts[ref] = (label, value)
        return ref

    def knows(self, ref: str) -> bool:
        return ref in self.facts


@dataclass(frozen=True)
class Draft:
    code: Code
    subject: str
    to: str
    title: str
    body_markers: str
    body: str
    drafter: str                     # "template" or "model"
    refused: tuple[str, ...] = ()    # violations of a refused model draft, if any


# --- further checks, on top of guard.scan ----------------------------------
# guard.scan catches digits in any script, English and Hindi number words, ratios and
# advice. A client-facing message needs more: numerals that are not decimal digits, Roman
# numerals, more number words, dates in words, links and addresses
# (a model must not invent where money goes), and Hindi or softer advice.

EXTRA_KINDS = {
    "numeral": "a numeral that is not a digit (Roman, circled, CJK and the like)",
    "number_word": "a number written as a word",
    "date_word": "a date or deadline written in words; dates are facts",
    "link": "a web address or email; links are facts, never typed",
    "advice": "advice, which Closebook does not give",
    "stray_brace": "a brace outside a marker",
    "facts_changed": "the facts are not the template's, in the template's order",
}


@dataclass(frozen=True)
class Issue(Violation):
    def describe(self) -> str:
        return f"“{self.text}”: {EXTRA_KINDS.get(self.kind) or Violation.describe(self).split(': ', 1)[1]}"


ROMAN = re.compile(r"(?<![\w])(?=[MDCLXVI]{2,}(?![\w]))M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})(?![\w])")
EXTRA_WORDS = re.compile(
    r"\b(?:dus|pachchees|pachees|pachis|sawa|savva|paun|lakhon|hazaron|hazaaron|karodon|crores|"
    r"quarter|quarters|thrice|fortnight|fortnights|dozen|dozens|score\s+of|fourty|ninty|nineteen|"
    r"single-digit|double-digit)\b|"
    r"(?:एक|दो|तीन|चार|पांच|पाँच|छह|सात|आठ|नौ|दस|बीस|पचास|सौ|हज़ार|हजार|लाख|करोड़|करोड)(?![\u0900-\u097F])",
    re.IGNORECASE)
DATE_WORDS = re.compile(
    r"\b(?:january|february|march|april|june|july|august|september|october|november|december|"
    r"jan|feb|apr|jun|jul|aug|sep|sept|oct|nov|dec|tomorrow|yesterday|"
    r"next\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday)|end\s+of\s+(?:the\s+)?(?:week|month))\b",
    re.IGNORECASE)
LINKS = re.compile(r"https?://|\bwww\.|\b[\w.+-]+@[\w-]+\.[\w.]+|\b[\w-]+\.(?:io|com|in|net|org|me|co|ly|link|pay|app)\b",
                   re.IGNORECASE)
MORE_ADVICE = re.compile(r"\b(?:chahiye|chaahiye|it\s+would\s+be\s+(?:wise|best|better)|wise\s+to|"
                         r"(?:should|must)\s+(?:pay|transfer|clear|settle|act)|"
                         r"consider\s+(?:paying|transferring|settling|clearing))\b", re.IGNORECASE)


def safe_name(name: str) -> str:
    """A name from a CSV as it may appear in a message: no braces, so it can never be a marker."""
    return re.sub(r"\s+", " ", (name or "").replace("{", "(").replace("}", ")")).strip()


def _blank_identifiers(text: str, identifiers) -> str:
    names = sorted({i for i in identifiers if i}, key=len, reverse=True)
    if not names:
        return text
    pat = re.compile(r"(?<![\w])(?:" + "|".join(re.escape(n) for n in names) + r")(?![\w])")
    return pat.sub(lambda m: " " * len(m.group()), text)


def check(text: str, ledger: Ledger) -> list[Violation]:
    """The guard's check, against this exception's ledger, plus Closebook's own checks."""
    t = normalise(text)
    if not t.strip():
        return [Violation("empty", "", 0)]
    out: list[Violation] = []
    for m in reversed(list(MARKER.finditer(t))):
        if not ledger.knows(m.group(1)):
            out.append(Violation("unknown_fact", m.group(), m.start()))
        t = t[:m.start()] + " " * (m.end() - m.start()) + t[m.end():]
    out += [Violation("malformed_marker", m.group(), m.start()) for m in LEFTOVER_BRACES.finditer(t)]
    t = LEFTOVER_BRACES.sub("  ", t)
    out += [Issue("stray_brace", m.group(), m.start()) for m in re.finditer(r"[{}]", t)]
    out += scan(t, ledger.identifiers)
    bare = _blank_identifiers(t, ledger.identifiers)
    out += [Issue("numeral", ch, k) for k, ch in enumerate(bare)
            if not ch.isdigit() and unicodedata.numeric(ch, None) is not None]
    for kind, pat in (("numeral", ROMAN), ("number_word", EXTRA_WORDS), ("date_word", DATE_WORDS),
                      ("link", LINKS), ("advice", MORE_ADVICE)):
        out += [Issue(kind, m.group().strip(), m.start()) for m in pat.finditer(bare)]
    return sorted(out, key=lambda v: v.offset)


def same_facts(text: str, template: str) -> bool:
    """A rewrite must cite exactly the template's facts, each where the template has it, in order:
    a dropped link, a swapped label ("closed {{F2}} of {{F1}}") or a repeated figure is refused."""
    def refs(x):
        return [m.group(1) for m in MARKER.finditer(normalise(x))]
    return refs(text) == refs(template)


def render(text: str, ledger: Ledger) -> str:
    """Render what check() read: the normalised text, so a hidden character cannot split a marker."""
    return MARKER.sub(lambda m: ledger.facts[m.group(1)][1], normalise(text))


def _amt(cur: str, x) -> str:
    return fmt(cur, x)


# --- facts per exception ---------------------------------------------------

def _ledger(e: Exception_, books: Books, res=None) -> tuple[Ledger, dict[str, str], Optional[Invoice]]:
    L = Ledger()
    inv = {i.number: i for i in books.invoices}.get(e.subject)
    pay = {p.payment_id: p for p in books.payments}.get(e.subject)
    m: dict[str, str] = {}
    if inv:
        L.identifiers.add(inv.number)
        m["inv"] = inv.number
        m["client"] = safe_name(inv.client)
        L.identifiers.add(m["client"])
        m["amount"] = L.add("invoice amount", _amt(inv.currency, inv.amount))
        m["issued"] = L.add("invoice date", f"{inv.issue_date:%d %b %Y}")
        if inv.is_export:
            due = realisation_due(inv.issue_date, inv.currency)
            m["due"] = L.add("FEMA realisation due date", f"{due.due:%d %b %Y}")
        if res is not None:      # what the close linked: references, matches and a person's links alike
            ls = [l for l in res.links if l.invoice_number == inv.number]
            got = sum((l.amount for l in ls), type(inv.amount)(0)) if ls else None
        else:                    # no close at hand: payments that name the invoice
            paid = [p for p in books.payments if p.invoice_ref == inv.number and p.currency == inv.currency]
            got = sum((p.amount for p in paid), type(inv.amount)(0)) if paid else None
        if got is not None:
            m["received"] = L.add("amount received", _amt(inv.currency, got))
            m["gap"] = L.add("difference", _amt(inv.currency, abs(inv.amount - got)))
        if res is not None:      # only a link for exactly what is open now; never a stale amount
            from .chase import current
            url = current(books, res).get(inv.number)
            if url:
                m["link"] = L.add("payment link", url)
        for a in [a for a in books.attempts if a.invoice_ref == inv.number][-1:]:
            L.identifiers.add(a.error_reason)
            m["reason"] = a.error_reason
    if pay:
        L.identifiers.update({pay.payment_id})
        m["pay"] = pay.payment_id
        m["payer"] = safe_name(pay.payer)
        if m["payer"]:
            L.identifiers.add(m["payer"])
        m["pamount"] = L.add("payment amount", _amt(pay.currency, pay.amount))
        m["pdate"] = L.add("payment date", f"{pay.created:%d %b %Y}")
        if pay.invoice_ref:
            L.identifiers.add(pay.invoice_ref)
            m["inv"] = pay.invoice_ref
            named = next((i for i in books.invoices if i.number == pay.invoice_ref), None)
            if named is not None and inv is None:
                m["amount"] = L.add("invoice amount", _amt(named.currency, named.amount))
    return L, m, inv


# --- templates: code-written, guard-checked --------------------------------
# Each returns (to, title, body with markers). Client-facing text is polite and
# plain; nothing is advice; every figure is a marker.

def _template(code: Code, m: dict[str, str], inv: Optional[Invoice], not_due: bool = False) -> tuple[str, str, str]:
    c, i = m.get("client", "there"), m.get("inv", "")
    pay_here = (f"\n\nYou can pay securely here: {{{{{m['link']}}}}}" if "link" in m else "")
    if code == Code.UNPAID and not_due:
        return ("client", f"Invoice {i}",
                f"Hello {c},\n\nFor your records: invoice {i}, dated {{{{{m['issued']}}}}}, for "
                f"{{{{{m['amount']}}}}}. No action is needed if payment is already scheduled."
                + (pay_here or " The payment link is on the invoice.") + "\n\nThank you.")
    if code == Code.UNPAID:
        return ("client", f"Payment reminder: invoice {i}",
                f"Hello {c},\n\nA gentle reminder that invoice {i}, dated {{{{{m['issued']}}}}}, "
                f"for {{{{{m['amount']}}}}} is still open on our side. If it has been paid, could you "
                "share the payment reference so we can match it?"
                + (pay_here or " Otherwise, the payment link on the invoice still works.")
                + "\n\nThank you.")
    if code in (Code.PARTIAL_PAYMENT, Code.OVERPAID) and "received" not in m:
        return ("you", f"Check payments on invoice {i}",
                f"Invoice {i} to {c} for {{{{{m['amount']}}}}} has payments that do not add up to it. "
                "Check the linked payments on the Closed and Log tabs before writing to the client.")
    if code == Code.PARTIAL_PAYMENT:
        return ("client", f"Balance on invoice {i}",
                f"Hello {c},\n\nThank you for your payment of {{{{{m['received']}}}}} against invoice "
                f"{i} for {{{{{m['amount']}}}}}. A balance of {{{{{m['gap']}}}}} remains open. Could you "
                "let us know when it will follow, or whether a deduction was intended?"
                + (f"\n\nThe balance can be paid here: {{{{{m['link']}}}}}" if "link" in m else "")
                + "\n\nThank you.")
    if code == Code.OVERPAID:
        return ("client", f"Overpayment on invoice {i}",
                f"Hello {c},\n\nWe received {{{{{m['received']}}}}} against invoice {i} for "
                f"{{{{{m['amount']}}}}}, which is {{{{{m['gap']}}}}} more than invoiced. Would you like "
                "it refunded, or credited to your next invoice?\n\nThank you.")
    if code == Code.PAYMENT_BLOCKED:
        return ("you", f"Client could not pay invoice {i}",
                f"{c} tried to pay invoice {i} for {{{{{m['amount']}}}}} and Razorpay refused it "
                f"({m.get('reason', 'reason not given')}). Until the cause is fixed, any foreign-"
                "currency link sent to a client will fail the same way. Check that international "
                "payments are enabled on the Razorpay account, then resend the link.")
    if code == Code.DUPLICATE_PAYMENT:
        return ("client", f"Duplicate payment for invoice {i}",
                f"Hello,\n\nPayment {m['pay']} of {{{{{m['pamount']}}}}} on {{{{{m['pdate']}}}}} "
                f"appears to repeat an earlier payment for invoice {i}, which was already settled in "
                "full. We will refund it unless you would like it held as credit. Please confirm."
                "\n\nThank you.")
    if code == Code.REALISATION_OVERDUE:
        return ("you", f"FEMA realisation overdue: {i}",
                f"Invoice {i} to {c} for {{{{{m['amount']}}}}} was due to be realised by "
                f"{{{{{m['due']}}}}} and is still unpaid. An AD bank can extend the period on request; "
                "raise it with the bank and the CA before the next export to this client.")
    if code in (Code.FIRA_MISSING, Code.FIRA_MISMATCH):
        what = "has no e-FIRA" if code == Code.FIRA_MISSING else "has an e-FIRA that disagrees with the payment"
        return ("Razorpay support", f"e-FIRA for invoice {i}",
                f"Hello,\n\nThe international payment received against invoice {i} for "
                f"{{{{{m['amount']}}}}} {what}. Could you issue or correct the e-FIRA for this "
                "payment? It is needed as proof of export for GST.\n\nThank you.")
    if code == Code.NOT_IN_BANK:
        return ("you", f"Settlement not in bank: {i}",
                f"The payment for invoice {i} ({{{{{m['amount']}}}}}) was settled by Razorpay, but its "
                "settlement does not appear on the bank statement with the expected amount. Check the "
                "settlement in the Razorpay dashboard against the bank statement.")
    if code == Code.LUT_NOT_IN_FORCE:
        return ("CA", f"Invoice outside LUT: {i}",
                f"Invoice {i} to {c} for {{{{{m['amount']}}}}} is dated {{{{{m['issued']}}}}}, when no "
                "Letter of Undertaking was in force, and was issued without IGST. Please review "
                "whether IGST is payable on it.")
    if code == Code.AWAITING_SETTLEMENT:
        return ("you", f"Awaiting settlement: {i}",
                f"Invoice {i} ({{{{{m['amount']}}}}}) is paid and captured, and waits for Razorpay to "
                "settle. Closebook will recheck it after settlement.")
    if code == Code.UNMATCHED_PAYMENT:
        return ("you", f"Unassigned payment {m.get('pay', '')}",
                f"Payment {m.get('pay', '')} from {m.get('payer', 'an unknown payer')} of "
                f"{{{{{m['pamount']}}}}} on {{{{{m['pdate']}}}}} fits no open invoice. Assign it to an "
                "invoice, or confirm it is not revenue.")
    if code == Code.AMBIGUOUS_MATCH:
        return ("you", f"Pick the invoice for {m.get('pay', '')}",
                f"Payment {m.get('pay', '')} from {m.get('payer', '')} of {{{{{m['pamount']}}}}} fits "
                "more than one open invoice equally well. Closebook will not guess: pick the invoice "
                "it settles.")
    if code == Code.NEEDS_REVIEW:
        return ("you", f"Check before chasing: {i}",
                f"Invoice {i} ({{{{{m['amount']}}}}}) may already be settled by a payment Closebook "
                "could not place with certainty. Resolve that payment before reminding the client.")
    if code == Code.ON_ACCOUNT:
        return ("client", "Your recent payment",
                f"Hello {m.get('payer') or 'there'},\n\nThank you for your payment of {{{{{m['pamount']}}}}} on "
                f"{{{{{m['pdate']}}}}}. We could not match it to an open invoice. Could you tell us which invoice "
                "or order it is for? Until then we hold it as a credit on your account.\n\nThank you.")
    if code == Code.CURRENCY_MISMATCH:
        return ("you", f"Paid in another currency: {m.get('pay', '')}",
                f"Payment {m.get('pay', '')} of {{{{{m['pamount']}}}}} names invoice {i}"
                + (f" for {{{{{m['amount']}}}}}" if "amount" in m else "")
                + ", which is in another currency. Closebook will not convert it: confirm whether it settles "
                "the invoice in full, or link it otherwise. A rupee receipt against an export invoice may need "
                "the AD bank's view for FEMA.")
    raise ValueError(code)


# --- optional model drafter ------------------------------------------------

Drafter = Callable[[str, str], str]   # (system, user) -> text

SYSTEM = (
    "You rewrite short finance follow-up messages so they read naturally. Rules: "
    "write every figure ONLY as the {{F..}} marker given; never type a digit, a number word, "
    "a percentage or a date; keep identifiers such as invoice numbers exactly as given; do not "
    "give advice, legal or tax opinions; keep it under one hundred and twenty words; return only "
    "the message body.")


def _user_prompt(to: str, body_markers: str, ledger: Ledger) -> str:
    labels = "\n".join(f"{{{{{ref}}}}} = {label}" for ref, (label, _) in ledger.facts.items())
    return f"Recipient: {to}\nFacts you may cite (as markers):\n{labels}\n\nDraft to rewrite:\n{body_markers}"


def anthropic_drafter(api_key: str, model: str = "claude-haiku-5-5") -> Drafter:
    def call(system: str, user: str) -> str:
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps({"model": model, "max_tokens": 400, "system": system,
                             "messages": [{"role": "user", "content": user}]}).encode(),
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        return "".join(b.get("text", "") for b in data.get("content", []))
    return call


def draft_for(e: Exception_, books: Books, drafter: Optional[Drafter] = None, not_due: bool = False,
              res=None, strict: bool = False) -> Draft:
    """`res`, the close, makes the draft exact: amounts received from every link (not only payments
    that name the invoice), and a payment link only if it is for exactly the amount open now."""
    ledger, m, inv = _ledger(e, books, res)
    to, title, body = _template(e.code, m, inv, not_due)
    v = check(body, ledger)
    if v:   # a template that fails the guard is a bug, not a draft: say so, never crash the queue
        if strict:
            raise AssertionError(f"template for {e.code} fails the guard: {[x.describe() for x in v]}")
        return Draft(e.code, e.subject, "you", f"No safe draft for {e.subject}",
                     body, "Closebook could not write this message without stating a figure in words "
                     "(" + "; ".join(x.describe() for x in v[:3]) + "). Write it yourself from the "
                     "details above.", "template", tuple(x.describe() for x in v))
    if drafter is None or to not in ("client", "Razorpay support"):
        return Draft(e.code, e.subject, to, title, body, render(body, ledger), "template")
    user = _user_prompt(to, body, ledger)
    refused: tuple[str, ...] = ()
    for attempt in range(2):
        try:
            text = drafter(SYSTEM, user).strip()
        except (urllib.error.URLError, OSError, ValueError, KeyError):
            break
        v = check(text, ledger)
        if not v and not same_facts(text, body):
            v = [Issue("facts_changed", "", 0)]
        if not v:
            return Draft(e.code, e.subject, to, title, text, render(text, ledger), "model", refused)
        refused = tuple(x.describe() for x in v)
        user += "\n\nYour draft was refused for: " + "; ".join(refused) + \
                "\nUse exactly the markers of the draft, in its order, and nothing else for figures, "\
                "dates or links; do not advise."
    return Draft(e.code, e.subject, to, title, body, render(body, ledger), "template", refused)


def drafter_from_env(env: dict[str, str]) -> Optional[Drafter]:
    key = env.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    return anthropic_drafter(key, env.get("CLOSEBOOK_MODEL", "claude-haiku-5-5")) if key else None
