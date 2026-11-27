"""Close the month: link payments to invoices, then check every link.

Deterministic, no model. Each pass is named and loose in at most one
dimension. Ties are broken first-in-first-out (oldest open invoice), the
ordinary accounting convention, and the scorecard measures where that is wrong.
"""

from __future__ import annotations

import re
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from .models import (Books, CloseResult, Code, Exception_, Invoice, Link,
                     Method, Payment, fmt)
from .rules import past_due_bar, realisation_due

WINDOW_DAYS = 120
ADVANCE_DAYS = 60     # a payment may arrive this long before its invoice is raised
MAX_COMBINATION = 4
SEARCH_BUDGET = 200_000   # combination-search steps per payment; past it, Closebook abstains
_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "gmbh", "pty",
             "co", "corp", "corporation", "bv", "plc", "and", "pvt", "private", "llp"}

ACTIONS = {
    Code.UNPAID: "Draft a payment reminder to the client.",
    Code.REALISATION_OVERDUE: "Past the FEMA realisation period: escalate and ask the AD bank about an extension.",
    Code.PARTIAL_PAYMENT: "Ask the client for the balance.",
    Code.OVERPAID: "Confirm with the client: refund or credit note.",
    Code.FIRA_MISSING: "Download the e-FIRA for this payment from the Razorpay dashboard.",
    Code.FIRA_MISMATCH: "e-FIRA disagrees with the payment: raise with Razorpay support.",
    Code.NOT_IN_BANK: "Settlement not on the bank statement: check settlement status and the bank.",
    Code.LUT_NOT_IN_FORCE: "Invoice dated outside any LUT: CA to review IGST liability.",
    Code.DUPLICATE_PAYMENT: "Same invoice paid twice: refund the duplicate.",
    Code.UNMATCHED_PAYMENT: "No invoice fits: a human assigns it.",
    Code.PAYMENT_BLOCKED: "The client tried to pay and Razorpay refused: fix the cause (e.g. enable international cards) and resend.",
    Code.AWAITING_SETTLEMENT: "Captured, not yet settled by Razorpay: recheck after settlement.",
    Code.AMBIGUOUS_MATCH: "Several invoices fit equally: a human picks; Closebook will not guess.",
    Code.NEEDS_REVIEW: "May be settled by an ambiguous payment: confirm before chasing the client.",
    Code.ON_ACCOUNT: "A client paid without a matching invoice: hold it as credit on account, or link it.",
    Code.CURRENCY_MISMATCH: "Paid in another currency than the invoice: confirm whether it settles it in full.",
}
BANK_LAG_DAYS = 5   # a settlement normally reaches the bank within this many days


def _m(cur: str, x) -> str:
    return fmt(cur, x)


def _d(x) -> str:
    return f"{x:%d %b %Y}"


def norm(name: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower().replace(".", "").replace("&", " and ")).split()
    return " ".join(w for w in words if w not in _SUFFIXES)


def close(books: Books) -> CloseResult:
    t0 = time.perf_counter()
    inv_by_no = {i.number: i for i in books.invoices}
    paid: dict[str, Decimal] = defaultdict(Decimal)
    links: list[Link] = []
    exc: list[Exception_] = []

    def flag(code: Code, subject: str, detail: str, candidates: tuple[str, ...] = ()) -> None:
        exc.append(Exception_(code, subject, detail, ACTIONS[code], candidates))

    def open_amount(i: Invoice) -> Decimal:
        return i.amount - paid[i.number]

    not_revenue = {d.payment_id for d in books.decisions if d.kind == "not_revenue"}
    accepted_keys = {(d.code, d.subject) for d in books.decisions if d.kind == "accept"}
    excluded = sorted(p.payment_id for p in books.payments
                      if p.payment_id in not_revenue or p.net <= 0)   # not revenue, or refunded in full
    pays = sorted((p for p in books.payments if p.payment_id not in excluded),
                  key=lambda p: (p.created, p.payment_id))

    # Pass 0: a person's links come first, and are never second-guessed. If a payment was
    # linked more than once, the latest decision is the one in force.
    by_pid = {p.payment_id: p for p in pays}
    manual_done: set[str] = set()
    latest: dict[str, object] = {}
    for d in books.decisions:            # the latest link or settles-in-full per payment is in force
        if d.kind in ("link", "link_fx") and d.payment_id in by_pid:
            latest[d.payment_id] = d
    for d in [d for d in books.decisions if latest.get(d.payment_id) is d and d.kind == "link"]:
        p = by_pid[d.payment_id]
        targets = [inv_by_no[n] for n in d.invoices if n in inv_by_no and inv_by_no[n].currency == p.currency]
        if not targets:
            continue          # recording refuses these; an old file's bad link is ignored, not applied
        remaining = p.net
        for k, i in enumerate(targets):
            share = remaining if k == len(targets) - 1 else min(remaining, max(open_amount(i), Decimal("0")))
            if share <= 0 and k < len(targets) - 1:
                continue
            links.append(Link(p.payment_id, i.number, share, Method.MANUAL,
                              (f"linked by {d.by or 'a person'}" + (f": {d.note}" if d.note else ""),)))
            paid[i.number] += share
            remaining -= share
        manual_done.add(p.payment_id)
    # Pass 0b: a person confirmed that a payment in another currency settles invoices in full.
    latest_fx = {pid: d for pid, d in latest.items() if d.kind == "link_fx" and pid not in manual_done}
    for pid, d in latest_fx.items():
        p = by_pid[pid]
        for n in d.invoices:
            i = inv_by_no.get(n)
            if i is None or open_amount(i) <= 0:
                continue
            share = open_amount(i)
            links.append(Link(pid, n, share, Method.MANUAL_FX,
                              (f"paid {_m(p.currency, p.net)} against a {i.currency} invoice",
                               f"confirmed as settling it in full by {d.by or 'a person'}")))
            paid[n] += share
        manual_done.add(pid)
    pays = [p for p in pays if p.payment_id not in manual_done]
    left: list[Payment] = []

    # Pass 1-2: the payment names its invoice (case and spaces as typed are forgiven).
    ref_key = {n.strip().upper(): i for n, i in inv_by_no.items()}
    fx_review: set[str] = set()
    for p in pays:
        inv = ref_key.get((p.invoice_ref or "").strip().upper())
        if inv is not None and inv.currency != p.currency:
            ref = books.ref_rates.rate(inv.currency, p.created) if books.ref_rates else None
            eq = (f"; {_m(inv.currency, inv.amount)} is about {_m('INR', inv.amount * ref)} at the reference "
                  f"rate that day" if ref and p.currency == "INR" else "")
            flag(Code.CURRENCY_MISMATCH, p.payment_id,
                 f"{_m(p.currency, p.net)} names {inv.number}, a {inv.currency} invoice{eq}", (inv.number,))
            fx_review.add(inv.number)
            continue
        if inv is None:
            left.append(p)
            continue
        if paid[inv.number] >= inv.amount:
            flag(Code.DUPLICATE_PAYMENT, p.payment_id,
                 f"{_m(p.currency, p.net)} references {inv.number}, already paid in full")
            continue
        method = Method.REF_EXACT if p.net == inv.amount else Method.REF_AMOUNT_DIFFERS
        ev = (f"notes.invoice_number={inv.number}",) + ((f"refunded {p.refunded}",) if p.refunded else ())
        links.append(Link(p.payment_id, inv.number, p.net, method, ev))
        paid[inv.number] += p.net

    # Candidate invoices per normalised client, oldest first.
    by_client: dict[tuple[str, str], list[Invoice]] = defaultdict(list)
    for i in sorted(books.invoices, key=lambda i: (i.issue_date, i.number)):
        by_client[(norm(i.client), i.currency)].append(i)
    # Two different clients whose names normalise alike ("Acme Ltd", "Acme Inc") cannot be told
    # apart by a payer name: a match on such a name is escalated, never made.
    names_by_key: dict[str, set[str]] = defaultdict(set)
    for i in books.invoices:
        names_by_key[norm(i.client)].add(i.client.strip().casefold())
    clashing = {k for k, v in names_by_key.items() if len(v) > 1}

    review: set[str] = set(fx_review)

    # Each client's invoices are sorted by date, so a date window is two binary searches, not a scan:
    # the close stays fast at thousands of invoices per client.
    dates_of = {k: [i.issue_date for i in v] for k, v in by_client.items()}

    def _span(p: Payment, lo: date, hi: date, left_open: bool = False) -> list[Invoice]:
        key = (norm(p.payer), p.currency)
        ds = dates_of.get(key)
        if not ds:
            return []
        a = (bisect_right if left_open else bisect_left)(ds, lo)
        return by_client[key][a:bisect_right(ds, hi)]

    def window_pool(p: Payment) -> list[Invoice]:
        return [i for i in _span(p, p.created - timedelta(days=WINDOW_DAYS), p.created) if paid[i.number] == 0]

    def advance_fits(p: Payment) -> list[Invoice]:
        """Invoices this payment could be an advance for: same client and currency, raised after it."""
        return [i for i in _span(p, p.created, p.created + timedelta(days=ADVANCE_DAYS), left_open=True)
                if paid[i.number] == 0 and i.amount == p.net]

    def ambiguous(p: Payment, cands: list[str]) -> None:
        flag(Code.AMBIGUOUS_MATCH, p.payment_id,
             f"{p.payer}, {_m(p.currency, p.net)}: fits {', '.join(cands)}", tuple(cands))
        review.update(cands)

    def combos_for(p: Payment, limit: int = 2) -> list[tuple[Invoice, ...]]:
        """Sets of 2..MAX_COMBINATION open invoices summing exactly to the payment, over the WHOLE
        window (no truncation). Depth-first with pruning; if the search would exceed SEARCH_BUDGET
        steps, the answer cannot be proven unique, so a sentinel forces an escalation."""
        target = p.net
        pool = sorted((i for i in window_pool(p) if 0 < i.amount < target),
                      key=lambda i: (i.amount, i.issue_date, i.number))
        cents = [int(i.amount * 100) for i in pool]        # integer paise: exact, and fast to add
        goal = int(target * 100)
        found: list[tuple[Invoice, ...]] = []
        steps = 0
        n = len(pool)

        class Stop(Exception):
            pass

        def walk(start: int, chosen: list[int], total: int) -> None:
            nonlocal steps
            for k in range(start, n):
                steps += 1
                if steps > SEARCH_BUDGET:
                    raise Stop
                t = total + cents[k]
                if t > goal:
                    break                          # sorted ascending: nothing later fits either
                if t == goal and chosen:
                    found.append(tuple(pool[j] for j in chosen + [k]))
                    if len(found) >= limit:
                        raise Stop
                elif len(chosen) + 1 < MAX_COMBINATION:
                    walk(k + 1, chosen + [k], t)
        try:
            walk(0, [], 0)
        except Stop:
            if steps > SEARCH_BUDGET and len(found) < limit:
                found = found + [()] * (limit - len(found))   # not provably unique
        return [tuple(sorted(c, key=lambda i: (i.issue_date, i.number))) for c in found]

    # Pass 3: exact amount, same client, inside the window. Exactly one fit, or abstain.
    still: list[Payment] = []
    for p in left:
        fits = [i for i in window_pool(p) if i.amount == p.net]
        if fits and norm(p.payer) in clashing:
            ambiguous(p, [i.number for i in fits])
        elif len(fits) == 1 and combos_for(p, 1):
            # one invoice fits, but so does a set of invoices: two explanations
            ambiguous(p, sorted({fits[0].number} | {i.number for c in combos_for(p, 200) for i in c}))
        elif len(fits) == 1 and advance_fits(p):
            # an older invoice fits, and so does one raised after the payment (an advance): ask
            ambiguous(p, [fits[0].number] + [i.number for i in advance_fits(p)])
        elif len(fits) == 1:
            hit = fits[0]
            links.append(Link(p.payment_id, hit.number, p.net, Method.CLIENT_AMOUNT_WINDOW,
                              (f"payer '{p.payer}' ~ client '{hit.client}'",
                               f"amount {_m(p.currency, p.net)} exact", "only candidate")))
            paid[hit.number] += p.net
        elif len(fits) > 1:
            ambiguous(p, [i.number for i in fits])
        else:
            still.append(p)

    # Pass 4: one payment settling several open invoices of the same client.
    # Search the most recent invoices in the window; exactly one combination, or abstain.
    unplaced: list[Payment] = []
    for p in still:
        found = combos_for(p)
        if len(found) == 1 and (norm(p.payer) in clashing or advance_fits(p)):
            ambiguous(p, [i.number for i in found[0]] + [i.number for i in advance_fits(p)])
        elif len(found) == 1:
            combo = found[0]
            for i in combo:
                links.append(Link(p.payment_id, i.number, i.amount, Method.CLIENT_COMBINATION,
                                  (f"{len(combo)} invoices sum to {_m(p.currency, p.net)}",
                                   "only combination")))
                paid[i.number] += i.amount
        elif found:
            ambiguous(p, sorted({i.number for c in combos_for(p, 200) for i in c}))
        else:
            unplaced.append(p)

    # Pass 5: an advance, paid before its invoice was raised: exactly one open invoice of the same
    # client and currency, raised within ADVANCE_DAYS after the payment, for exactly the amount.
    known_clients = {k[0] for k in by_client}
    for p in unplaced:
        fits = advance_fits(p)
        later = [i for i in fits if i.number not in review]
        if fits and len(later) < len(fits):      # an invoice another payment may already cover: ask
            ambiguous(p, [i.number for i in fits])
        elif len(later) == 1 and norm(p.payer) not in clashing:
            i = later[0]
            links.append(Link(p.payment_id, i.number, p.net, Method.ADVANCE,
                              (f"paid {(i.issue_date - p.created).days} days before the invoice",
                               f"payer '{p.payer}' ~ client '{i.client}'", "only invoice that fits")))
            paid[i.number] += p.net
        elif len(later) > 1 or (later and norm(p.payer) in clashing):
            ambiguous(p, [i.number for i in later])
        elif norm(p.payer) in known_clients:
            flag(Code.ON_ACCOUNT, p.payment_id,
                 f"{p.payer}, {_m(p.currency, p.net)} on {_d(p.created)}: from a known client, but no open "
                 "invoice fits; credit on account until it is invoiced or linked")
        else:
            flag(Code.UNMATCHED_PAYMENT, p.payment_id,
                 f"{p.payer or 'unknown payer'}, {_m(p.currency, p.net)} on {_d(p.created)}: no invoice fits")

    # Invariant: every payment is linked, flagged, or excluded, and only one of those.
    linked_ids = {l.payment_id for l in links}
    flagged_ids = {e.subject for e in exc if e.subject in {p.payment_id for p in books.payments}}
    if (linked_ids | flagged_ids | set(excluded)) != {p.payment_id for p in books.payments} \
            or linked_ids & flagged_ids or linked_ids & set(excluded):
        raise RuntimeError("reconcile invariant broken: a payment fell through or was counted twice")

    # Checks per invoice.
    pay_by_id = {p.payment_id: p for p in books.payments}
    fira_by_pay = {f.payment_id: f for f in books.firas}
    bank_by_utr = {b.utr: b for b in books.bank if b.utr}
    used_lines: set[int] = set()

    settle_net: dict[str, Decimal] = defaultdict(Decimal)
    first_seen: dict[str, date] = {}
    for p in books.payments:
        refund_inr = (p.amount_inr * min(p.refunded, p.amount) / p.amount) if p.amount and p.refunded else 0
        settle_net[p.settlement_id] += p.amount_inr - p.fee - refund_inr   # fee already includes GST
        if p.settlement_id:
            first_seen[p.settlement_id] = max(first_seen.get(p.settlement_id, p.created), p.created)

    # Each settlement is found on the statement once, before any invoice is checked: by its UTR
    # (its own column, or a token in the narration), else, for statements that drop the UTR, by
    # exact amount, a RAZORPAY narration and a date inside the lag window. One line, one settlement.
    banked: dict[str, object] = {}
    bank_result: dict[str, tuple[bool, str]] = {}
    utr_of = {p.settlement_id: p.utr for p in books.payments if p.settlement_id}
    for sid in sorted(first_seen, key=lambda x: (first_seen[x], x)):
        s = books.settlements.get(sid)
        expected = s.amount if s else settle_net[sid]
        utr = (s.utr if s and s.utr else utr_of.get(sid, ""))
        line = bank_by_utr.get(utr) if utr else None
        if line is None and utr:
            line = next((x for x in books.bank if utr in re.split(r"[^A-Za-z0-9]+", x.narration)
                         or utr in re.split(r"[^A-Za-z0-9]+", x.utr)), None)
        if line is not None:
            banked[sid] = line
            bank_result[sid] = (line.amount == expected, f"UTR {utr}")
            continue
        made = s.created if s else first_seen[sid]
        for k, x in enumerate(books.bank):
            if (k not in used_lines and not x.utr and x.amount == expected and "razorpay" in x.narration.lower()
                    and made <= x.credit_date <= made + timedelta(days=BANK_LAG_DAYS)):
                used_lines.add(k)
                banked[sid] = x
                bank_result[sid] = (True, f"amount and date, narration '{x.narration}'")
                break
        else:
            bank_result[sid] = (False, f"UTR {utr or 'unknown'}")

    def in_bank(p: Payment) -> tuple[bool, str]:
        return bank_result.get(p.settlement_id, (False, "no settlement"))

    links_by_inv: dict[str, list[Link]] = defaultdict(list)
    for l in links:
        links_by_inv[l.invoice_number].append(l)

    blocked: dict[str, list] = defaultdict(list)
    for a in books.attempts:
        if a.invoice_ref:
            blocked[a.invoice_ref].append(a)

    for inv in books.invoices:
        n = inv.number
        if inv.is_export and not any(lut.covers(inv.issue_date) for lut in books.luts):
            flag(Code.LUT_NOT_IN_FORCE, n, f"issued {_d(inv.issue_date)}, no LUT in force")
        ls = links_by_inv.get(n, [])
        if not ls and blocked.get(n):
            a = blocked[n][-1]
            flag(Code.PAYMENT_BLOCKED, n,
                 f"{len(blocked[n])} attempt(s) refused: {a.error_reason} ({_m(a.currency, a.amount)})")
        if not ls and n in review:
            flag(Code.NEEDS_REVIEW, n, "candidate of an ambiguous payment")
            continue
        if not ls and inv.amount <= 0:
            continue                      # a credit note or a zero invoice: nothing to collect
        if not ls:
            flag(Code.UNPAID, n, f"{_m(inv.currency, inv.amount)} from {inv.client}, issued {_d(inv.issue_date)}")
            due = realisation_due(inv.issue_date, inv.currency)
            if inv.is_export and due.due < books.as_of:
                bar = ("; over a year past due: regulation 13 allows further exports only against "
                       "full advance or an irrevocable LC") if past_due_bar(due.due, books.as_of) else ""
                flag(Code.REALISATION_OVERDUE, n, f"realisation was due {_d(due.due)} ({due.cite()}){bar}")
            continue
        got = sum((l.amount for l in ls), Decimal("0"))
        if got < inv.amount:
            flag(Code.PARTIAL_PAYMENT, n, f"received {_m(inv.currency, got)} of {_m(inv.currency, inv.amount)}")
            due = realisation_due(inv.issue_date, inv.currency)
            if inv.is_export and due.due < books.as_of:   # FEMA wants the full value realised
                flag(Code.REALISATION_OVERDUE, n, f"{_m(inv.currency, inv.amount - got)} still unrealised; "
                     f"realisation was due {_d(due.due)} ({due.cite()})")
        elif got > inv.amount:
            flag(Code.OVERPAID, n, f"received {_m(inv.currency, got)} against {_m(inv.currency, inv.amount)}")
        for l in ls:
            p = pay_by_id[l.payment_id]
            f = fira_by_pay.get(p.payment_id)
            if not inv.is_export:
                pass                      # domestic: no FIRA needed
            elif f is None:
                flag(Code.FIRA_MISSING, n, f"no e-FIRA for {p.payment_id}")
            elif f.currency != p.currency or f.amount != p.amount:
                flag(Code.FIRA_MISMATCH, n,
                     f"e-FIRA {f.fira_no} says {_m(f.currency, f.amount)}, payment is {_m(p.currency, p.amount)}")
            if not p.settlement_id:
                flag(Code.AWAITING_SETTLEMENT, n, f"{p.payment_id} captured {_d(p.created)}, not yet settled")
                continue
            ok, how = in_bank(p)
            if not ok:
                flag(Code.NOT_IN_BANK, n, f"settlement {p.settlement_id} ({how}) not on the statement with the expected amount")

    accepted = [e for e in exc if (e.code.value, e.subject) in accepted_keys]
    exc = [e for e in exc if (e.code.value, e.subject) not in accepted_keys]
    flagged = {e.subject for e in exc}
    closed = [i.number for i in books.invoices if i.number not in flagged]
    res = CloseResult(links, exc, closed, accepted=accepted, excluded=excluded, banked=banked)
    res.seconds = time.perf_counter() - t0
    res.records = len(books.invoices) + len(books.payments) + len(books.firas) + len(books.bank)
    res.fee_inr = sum((p.fee for p in books.payments), Decimal("0"))
    res.tax_inr = sum((p.tax for p in books.payments), Decimal("0"))   # part of fee_inr
    return res
