"""Seeded synthetic month-end batch with ground truth.

The generator writes the truth; the reconciler never reads it. Defects are
planted at realistic rates, and some cases are deliberately hard (payer name
on a card that differs from the client, retainer invoices of equal amounts
paid out of order) so the scorecard measures something real.
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal

from .rules import realisation_due
from .models import Attempt, BankCredit, Books, Code, Fira, Invoice, Lut, Payment, Settlement, money

CLIENTS = [
    ("Acme Inc", "US", "USD", ["ACME INC.", "Acme, Inc.", "acme inc"]),
    ("Brightline LLC", "US", "USD", ["BRIGHTLINE LLC", "Brightline"]),
    ("Kestrel Labs Ltd", "GB", "GBP", ["KESTREL LABS LIMITED", "Kestrel Labs"]),
    ("Nordwind GmbH", "DE", "EUR", ["NORDWIND GMBH", "Nordwind"]),
    ("Harbour & Co Pty Ltd", "AU", "AUD", ["HARBOUR AND CO PTY LTD", "Harbour & Co"]),
    ("Pixelforge Corp", "US", "USD", ["PIXELFORGE CORPORATION", "Pixelforge Corp."]),
    ("Lumen Studio BV", "NL", "EUR", ["LUMEN STUDIO B.V.", "Lumen Studio"]),
    ("Atlas Ventures Inc", "CA", "USD", ["ATLAS VENTURES INC", "Atlas Ventures"]),
    ("Tidewater Ltd", "GB", "GBP", ["TIDEWATER LIMITED", "Tidewater Ltd."]),
    ("Quarry Analytics LLC", "US", "USD", ["QUARRY ANALYTICS", "Quarry Analytics LLC"]),
]
RETAINER_CLIENTS = {"Acme Inc", "Nordwind GmbH"}   # same amount every month
# Payment terms: each client pays about this many days after the invoice, +/- 5.
TERMS = {"Acme Inc": 30, "Brightline LLC": 15, "Kestrel Labs Ltd": 45, "Nordwind GmbH": 21,
         "Harbour & Co Pty Ltd": 30, "Pixelforge Corp": 7, "Lumen Studio BV": 30,
         "Atlas Ventures Inc": 45, "Tidewater Ltd": 15, "Quarry Analytics LLC": 30,
         "Mehta Retail Pvt Ltd": 10}
CARD_HOLDERS = ["J SMITH", "M GARCIA", "A KUMAR", "L CHEN"]
# USD from Razorpay's own base_amount on a test attempt (USD 1,200 -> INR 1,09,201.95, Nov 2026);
# the others are illustrative, scaled from it.
RATES = {"USD": Decimal("91.00"), "EUR": Decimal("98.50"),
         "GBP": Decimal("115.00"), "AUD": Decimal("59.80")}
FEE_RATE = Decimal("0.03")     # international, illustrative
DOMESTIC_FEE_RATE = Decimal("0.022")   # observed: a domestic card payment of INR 25,000 cost INR 550 + GST
DOMESTIC = ("Mehta Retail Pvt Ltd", "IN", "INR", ["MEHTA RETAIL PRIVATE LIMITED", "Mehta Retail"])
NO_UTR_SHARE = 0.25
OVERCHARGE_SHARE = 0.04     # international payments charged 3.5% before GST instead of the agreed 3%
LATE_SETTLEMENT_SHARE = 0.06
CONTRACT = {"international_pct": "3.00", "domestic_pct": "2.20"}   # the demo's agreed Razorpay pricing    # bank lines whose statement prints no UTR: matched on amount, date and narration
GST_ON_FEE = Decimal("0.18")
AS_OF = date(2026, 11, 30)
LUTS = [
    Lut("AD0704240001111", date(2024, 4, 1), date(2025, 3, 31)),
    Lut("AD0703250012345", date(2025, 4, 1), date(2026, 3, 31)),
    # next LUT filed late: invoices 1-19 April 2026 are not covered
    Lut("AD0704260067890", date(2026, 4, 20), date(2027, 3, 31)),
]

# scenario -> weight
SCENARIOS = {
    "clean_ref": 34, "clean_noref": 14, "combined": 7, "partial": 6,
    "overpaid": 2, "unpaid": 6, "unpaid_old": 4, "fira_missing": 5,
    "fira_mismatch": 4, "not_in_bank": 4, "duplicate": 3, "card_payer": 4,
    "retainer_swap": 3, "blocked": 3, "refund": 3, "domestic": 5,
    "advance": 3, "on_account": 2, "inr_paid": 2,
}
RECENT_SHARE = 15   # one invoice in fifteen was issued in the last six weeks and is simply not due yet


@dataclass
class Truth:
    links: set[tuple[str, str]] = field(default_factory=set)
    codes: set[tuple[str, str]] = field(default_factory=set)
    scenario: dict[str, str] = field(default_factory=dict)


@dataclass
class Batch:
    books: Books
    truth: Truth


def _utr(sid: str) -> str:
    return f"UTR{zlib.crc32(sid.encode()):010d}"


def DOMESTIC_PAYER_OF(client):
    """The same client, paying in INR (e.g. through an Indian card or subsidiary)."""
    name, _, _, variants = client
    return (name, "IN", "INR", variants)


def generate(n: int = 120, seed: int = 7) -> Batch:
    rnd = random.Random(seed)
    from .rates import synthetic
    refx = synthetic(RATES, date(2025, 1, 1), AS_OF)
    invoices: list[Invoice] = []
    payments: list[Payment] = []
    firas: list[Fira] = []
    settlements: dict[str, list[Payment]] = {}
    attempts: list[Attempt] = []
    skip_bank: set[str] = set()
    truth = Truth()
    counter = {"inv": 0, "pay": 0, "setl": 0}
    retainer_amount = {c: money(rnd.choice([1500, 2000, 2500])) for c in sorted(RETAINER_CLIENTS)}   # sorted: a set's order changes per process

    def new_invoice(client, issue: date, amount=None) -> Invoice:
        counter["inv"] += 1
        name, country, cur, _ = client
        amt = amount if amount is not None else (
            retainer_amount[name] if name in RETAINER_CLIENTS
            else money(rnd.randrange(300, 9000, 25)))
        inv = Invoice(f"CB-{issue:%y%m}-{counter['inv']:04d}", issue, name, country, cur, amt)
        invoices.append(inv)
        if country != "IN" and not any(lut.covers(issue) for lut in LUTS):   # domestic: no LUT needed
            truth.codes.add((Code.LUT_NOT_IN_FORCE.value, inv.number))
        return inv

    def pay(client, when: date, amount: Decimal, ref, payer=None,
            fira="ok", bank=True, refunded=Decimal("0")) -> Payment:
        counter["pay"] += 1
        name, _, cur, variants = client
        # Razorpay converts below the day's reference rate: its FX markup, 0.3% to 1.8% here.
        rate = (Decimal(1) if cur == "INR" else
                (refx.rate(cur, when) or RATES[cur])
                * (Decimal(1) - Decimal(rnd.uniform(0.003, 0.018)).quantize(Decimal("0.0001"))))
        inr = money(amount * rate)
        base = money(inr * (DOMESTIC_FEE_RATE if cur == "INR" else FEE_RATE))
        tax = money(base * GST_ON_FEE)
        fee = base + tax                    # Razorpay's fee includes the GST
        if bank:
            sid = f"setl_{when:%y%m%d}"
        else:
            counter["setl"] += 1
            sid = f"setl_x{counter['setl']:04d}"
            skip_bank.add(sid)
        p = Payment(f"pay_{counter['pay']:06d}", when, payer or rnd.choice(variants + [name]),
                    cur, amount, inr, fee, tax, sid, _utr(sid), ref, refunded)
        payments.append(p)
        settlements.setdefault(sid, []).append(p)
        if fira == "ok":
            firas.append(Fira(f"FIRA{counter['pay']:07d}", p.payment_id, cur, amount, inr))
        elif fira == "mismatch":
            off = money(amount * Decimal("0.97"))   # issued net of fee by mistake
            firas.append(Fira(f"FIRA{counter['pay']:07d}", p.payment_id, cur, off, money(off * rate)))
        return p

    def issue_date() -> date:
        return date(2026, 1, 5) + timedelta(days=rnd.randrange(0, 293))   # up to late October

    def paid_on(d: date) -> date:
        lag = TERMS[client[0]] + rnd.randrange(-5, 6)      # `client` is the invoice being paid
        return min(d + timedelta(days=max(lag, 1)), AS_OF - timedelta(days=1))

    names = list(SCENARIOS)
    weights = [SCENARIOS[k] for k in names]
    recent = n // RECENT_SHARE
    while len(invoices) < n - recent:
        sc = rnd.choices(names, weights)[0]
        client = rnd.choice(CLIENTS)
        if sc == "domestic":
            client = DOMESTIC
        if sc == "advance" and client[0] in RETAINER_CLIENTS:
            client = next(c for c in CLIENTS if c[0] not in RETAINER_CLIENTS)
        if sc in ("retainer_swap",):
            pick = rnd.choice(sorted(RETAINER_CLIENTS))
            client = next(c for c in CLIENTS if c[0] == pick)
        if sc == "unpaid_old":
            d = date(2025, 2, 1) + timedelta(days=rnd.randrange(0, 300))
        else:
            d = issue_date()
        inv = new_invoice(client, d)
        truth.scenario[inv.number] = sc
        link = lambda p, i=inv: truth.links.add((p.payment_id, i.number))  # noqa: E731
        code = lambda c, s=inv.number: truth.codes.add((c.value, s))  # noqa: E731

        if sc == "clean_ref":
            link(pay(client, paid_on(d), inv.amount, inv.number))
        elif sc == "clean_noref":
            link(pay(client, paid_on(d), inv.amount, None))
        elif sc == "combined":
            others = [new_invoice(client, d + timedelta(days=rnd.randrange(1, 20)))
                      for _ in range(rnd.choice([1, 2]))]
            group = [inv] + others
            p = pay(client, paid_on(max(i.issue_date for i in group)),
                    sum((i.amount for i in group), Decimal("0")), None)
            for i in group:
                truth.links.add((p.payment_id, i.number))
                truth.scenario[i.number] = "combined"
        elif sc == "partial":
            part = money(inv.amount * Decimal(rnd.choice(["0.5", "0.6", "0.75", "0.9"])))
            link(pay(client, paid_on(d), part, inv.number))
            code(Code.PARTIAL_PAYMENT)
            if realisation_due(d).due < AS_OF:
                code(Code.REALISATION_OVERDUE)
        elif sc == "refund":
            # paid a little too much, and the extra was refunded: what is kept equals the invoice
            extra = money(rnd.choice([50, 100, 150]))
            link(pay(client, paid_on(d), inv.amount + extra, inv.number, refunded=extra))
        elif sc == "domestic":
            # an Indian client paying in rupees: no e-FIRA, LUT or FEMA checks apply
            link(pay(client, paid_on(d), inv.amount, rnd.choice([inv.number, None]), fira="none"))
        elif sc == "advance":
            # paid before the invoice was raised (an advance), no reference
            link(pay(client, d - timedelta(days=rnd.randrange(3, 21)), inv.amount, None))
        elif sc == "on_account":
            # the client also sends an odd sum that matches nothing: credit on account
            odd = money(Decimal(rnd.randrange(30000, 90000)) / 100 + Decimal("0.37"))
            p = pay(client, paid_on(d), odd, None, payer=client[0])
            truth.codes.add((Code.ON_ACCOUNT.value, p.payment_id))
            link(pay(client, paid_on(d), inv.amount, inv.number))
        elif sc == "inr_paid":
            # an export invoice paid in rupees, naming the invoice: a person decides if it settles it
            inr_amt = money(inv.amount * (refx.rate(inv.currency, paid_on(d)) or RATES[inv.currency]))
            p = pay(DOMESTIC_PAYER_OF(client), paid_on(d), inr_amt, inv.number, fira="none")
            truth.codes.add((Code.CURRENCY_MISMATCH.value, p.payment_id))
        elif sc == "overpaid":
            link(pay(client, paid_on(d), inv.amount + money(rnd.choice([25, 50, 100])), inv.number))
            code(Code.OVERPAID)
        elif sc in ("unpaid", "unpaid_old"):
            code(Code.UNPAID)
            if realisation_due(d).due < AS_OF:
                code(Code.REALISATION_OVERDUE)
        elif sc == "fira_missing":
            link(pay(client, paid_on(d), inv.amount, inv.number, fira="none"))
            code(Code.FIRA_MISSING)
        elif sc == "fira_mismatch":
            link(pay(client, paid_on(d), inv.amount, inv.number, fira="mismatch"))
            code(Code.FIRA_MISMATCH)
        elif sc == "not_in_bank":
            link(pay(client, paid_on(d), inv.amount, inv.number, bank=False))
            code(Code.NOT_IN_BANK)
        elif sc == "duplicate":
            first = paid_on(d)
            link(pay(client, first, inv.amount, inv.number))
            dup = pay(client, first + timedelta(days=rnd.randrange(0, 3)), inv.amount, inv.number)
            truth.codes.add((Code.DUPLICATE_PAYMENT.value, dup.payment_id))
        elif sc == "card_payer":
            # paid by a person's card, no reference: genuinely unplaceable
            p = pay(client, paid_on(d), inv.amount, None, payer=rnd.choice(CARD_HOLDERS))
            truth.links.add((p.payment_id, inv.number))
        elif sc == "blocked":
            # client tried to pay; Razorpay refused (observed in test mode)
            counter["pay"] += 1
            attempts.append(Attempt(f"pay_{counter['pay']:06d}", paid_on(d), inv.currency, inv.amount,
                                    inv.number, "international_transaction_not_allowed"))
            code(Code.UNPAID)
            code(Code.PAYMENT_BLOCKED)
            if realisation_due(d).due < AS_OF:
                code(Code.REALISATION_OVERDUE)
        elif sc == "retainer_swap":
            # two retainer invoices a month apart; the later one is paid first, no refs
            later = new_invoice(client, d + timedelta(days=30))
            truth.scenario[later.number] = "retainer_swap"
            p_later = pay(client, later.issue_date + timedelta(days=3), later.amount, None)
            p_early = pay(client, later.issue_date + timedelta(days=12), inv.amount, None)
            truth.links.add((p_later.payment_id, later.number))
            truth.links.add((p_early.payment_id, inv.number))

    # invoices issued in the last six weeks: open, not late. A separate random stream, so the
    # rest of the batch is the same with or without them.
    rnd_recent = random.Random(seed * 7919 + 1)
    for _ in range(max(0, n - len(invoices))):   # combined payments can overshoot the loop's target
        client = rnd_recent.choice(CLIENTS)
        d = AS_OF - timedelta(days=rnd_recent.randrange(5, 46))
        amt = None if client[0] in RETAINER_CLIENTS else money(rnd_recent.randrange(300, 9000, 25))
        inv = new_invoice(client, d, amt)
        truth.scenario[inv.number] = "recent"
        truth.codes.add((Code.UNPAID.value, inv.number))

    # stray payments that belong to no invoice
    for _ in range(max(2, n // 40)):
        counter["pay"] += 1
        cur = rnd.choice(list(RATES))
        amt = money(rnd.randrange(50, 800, 5))
        inr = money(amt * RATES[cur])
        base = money(inr * FEE_RATE)
        when = date(2026, 3, 1) + timedelta(days=rnd.randrange(0, 200))
        sid = f"setl_{when:%y%m%d}"
        p = Payment(f"pay_{counter['pay']:06d}", when, rnd.choice(["Unknown Sender", "D LEE", "Orbit Media"]),
                    cur, amt, inr, base + money(base * GST_ON_FEE), money(base * GST_ON_FEE), sid,
                    _utr(sid), None)
        payments.append(p)
        settlements.setdefault(sid, []).append(p)
        firas.append(Fira(f"FIRA{counter['pay']:07d}", p.payment_id, cur, amt, inr))
        truth.codes.add((Code.UNMATCHED_PAYMENT.value, p.payment_id))

    # card-payer payments are unmatched too, from the reconciler's point of view
    for pid, inv_no in list(truth.links):
        if truth.scenario.get(inv_no) == "card_payer":
            truth.codes.add((Code.UNMATCHED_PAYMENT.value, pid))
            truth.codes.add((Code.UNPAID.value, inv_no))
            inv = next(i for i in invoices if i.number == inv_no)
            if realisation_due(inv.issue_date).due < AS_OF:
                truth.codes.add((Code.REALISATION_OVERDUE.value, inv_no))

    # Settlements and the bank lines that pay them out. A separate random stream decides which
    # statement lines print no UTR, so the rest of the batch does not change with it.
    rnd_bank = random.Random(seed * 31 + 7)
    # A few payments charged above the agreed fee, and a few settlements that reached the bank late:
    # what the Razorpay audit should find. Planted on their own random stream.
    rnd_audit = random.Random(seed * 53 + 11)
    for k, p in enumerate(payments):
        if p.currency != "INR" and rnd_audit.random() < OVERCHARGE_SHARE:
            base = money(p.amount_inr * Decimal("0.035"))
            payments[k] = p = replace(p, fee=base + money(base * GST_ON_FEE), tax=money(base * GST_ON_FEE))
            settlements[p.settlement_id] = [p if x.payment_id == p.payment_id else x
                                            for x in settlements[p.settlement_id]]
    bank, setl = [], {}
    for sid, ps in sorted(settlements.items()):
        net = money(sum((p.amount_inr - p.fee - (p.amount_inr * p.refunded / p.amount if p.refunded else 0)
                         for p in ps), Decimal("0")))
        made = max(p.created for p in ps)
        setl[sid] = Settlement(sid, net, ps[0].utr, made)
        if sid in skip_bank:
            continue
        if rnd_bank.random() < NO_UTR_SHARE:
            bank.append(BankCredit(made + timedelta(days=2), "", net, "NEFT CR-RAZORPAY SOFTWARE PVT LTD-SETTLEMENT"))
        else:
            late = 9 if rnd_audit.random() < LATE_SETTLEMENT_SHARE else 2
            bank.append(BankCredit(made + timedelta(days=late), ps[0].utr, net, f"NEFT CR-{ps[0].utr}-RAZORPAY"))

    rnd.shuffle(payments)
    books = Books(invoices, payments, firas, bank, list(LUTS), AS_OF, attempts, setl, ref_rates=refx)
    return Batch(books, truth)
