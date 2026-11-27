"""Records Closebook reconciles. Money is Decimal, always."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
from typing import Optional


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def group_in(x) -> str:
    """Indian digit grouping: 1428882.55 -> 14,28,882.55."""
    q = Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sign = "-" if q < 0 else ""
    whole, frac = f"{abs(q):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}{whole}.{frac}"


def fmt(cur: str, x) -> str:
    """An amount as an Indian finance reader expects it: INR grouped in lakhs, others in thousands."""
    return f"{cur} {group_in(x)}" if cur == "INR" else f"{cur} {Decimal(str(x)):,.2f}"


@dataclass(frozen=True)
class Invoice:
    """An export invoice. country "IN" means domestic: no FIRA, LUT or FEMA checks."""

    number: str
    issue_date: date
    client: str
    country: str
    currency: str
    amount: Decimal

    @property
    def is_export(self) -> bool:
        return self.country != "IN"


@dataclass(frozen=True)
class Payment:
    """One payment row from Razorpay's settlement recon API."""

    payment_id: str
    created: date
    payer: str
    currency: str
    amount: Decimal          # in the payment currency
    amount_inr: Decimal      # gross INR (base_amount for international payments)
    fee: Decimal             # INR, Razorpay's fee INCLUDING GST (observed: fee 649 = 550 + tax 99)
    tax: Decimal             # INR, the GST part of fee; never subtract it twice
    settlement_id: str       # "" until Razorpay settles the payment
    utr: str                 # "" until settled
    invoice_ref: Optional[str] = None   # notes.invoice_number, often absent
    refunded: Decimal = Decimal("0")    # amount_refunded, in the payment currency

    @property
    def net(self) -> Decimal:
        """What the exporter keeps of this payment, in its currency."""
        return self.amount - self.refunded


@dataclass(frozen=True)
class Settlement:
    """A Razorpay settlement: the one bank credit that pays out many payments."""

    settlement_id: str
    amount: Decimal          # INR actually paid out (after fees, refunds, adjustments)
    utr: str
    created: date


@dataclass(frozen=True)
class Attempt:
    """A payment Razorpay refused, e.g. international_transaction_not_allowed."""

    payment_id: str
    created: date
    currency: str
    amount: Decimal
    invoice_ref: Optional[str]
    error_reason: str
    error_description: str = ""
    base_amount_inr: Optional[Decimal] = None


@dataclass(frozen=True)
class Fira:
    fira_no: str
    payment_id: str
    currency: str
    amount: Decimal
    inr_amount: Decimal
    purpose_code: str = "P0802"


@dataclass(frozen=True)
class BankCredit:
    credit_date: date
    utr: str                 # "" if the statement line carries none we can read
    amount: Decimal
    narration: str = ""


@dataclass(frozen=True)
class Decision:
    """A person's call, fed back into the next close.

    link         payment_id settles invoices (in order); Closebook stops guessing
    not_revenue  payment_id is not an export receipt (e.g. a transfer); leave it out
    accept       code + subject signed off by a person (e.g. CA reviewed the LUT gap)
    """

    kind: str
    payment_id: str = ""
    invoices: tuple[str, ...] = ()
    code: str = ""
    subject: str = ""
    note: str = ""
    by: str = ""
    at: str = ""
    id: str = ""          # set when recorded
    target: str = ""      # for an undo: the id of the decision it withdraws


@dataclass(frozen=True)
class Lut:
    arn: str
    valid_from: date
    valid_to: date

    def covers(self, d: date) -> bool:
        return self.valid_from <= d <= self.valid_to


@dataclass
class Books:
    invoices: list[Invoice]
    payments: list[Payment]
    firas: list[Fira]
    bank: list[BankCredit]
    luts: list[Lut]
    as_of: date
    attempts: list[Attempt] = field(default_factory=list)
    settlements: dict[str, Settlement] = field(default_factory=dict)
    decisions: list[Decision] = field(default_factory=list)
    pay_links: dict[str, tuple[str, Decimal]] = field(default_factory=dict)  # invoice -> (URL, amount), open links
    ref_rates: object = None          # rates.RefRates: reference INR rates, if any were added
    config: dict = field(default_factory=dict)      # data/config.json (contract, refund inputs, ...)
    log: list = field(default_factory=list)         # every decision in force (sent, promise, lock, ...)


class Method(str, Enum):
    REF_EXACT = "REF_EXACT"
    REF_AMOUNT_DIFFERS = "REF_AMOUNT_DIFFERS"
    CLIENT_AMOUNT_WINDOW = "CLIENT_AMOUNT_WINDOW"
    CLIENT_COMBINATION = "CLIENT_COMBINATION"
    MANUAL = "MANUAL"                          # a person linked it
    ADVANCE = "ADVANCE"                        # paid before the invoice was raised: one exact fit
    MANUAL_FX = "MANUAL_FX"                    # paid in another currency; a person confirmed it settles in full


class Code(str, Enum):
    UNPAID = "UNPAID"
    REALISATION_OVERDUE = "REALISATION_OVERDUE"
    PARTIAL_PAYMENT = "PARTIAL_PAYMENT"
    OVERPAID = "OVERPAID"
    FIRA_MISSING = "FIRA_MISSING"
    FIRA_MISMATCH = "FIRA_MISMATCH"
    NOT_IN_BANK = "NOT_IN_BANK"
    LUT_NOT_IN_FORCE = "LUT_NOT_IN_FORCE"
    DUPLICATE_PAYMENT = "DUPLICATE_PAYMENT"
    UNMATCHED_PAYMENT = "UNMATCHED_PAYMENT"
    PAYMENT_BLOCKED = "PAYMENT_BLOCKED"          # client tried, Razorpay refused
    AWAITING_SETTLEMENT = "AWAITING_SETTLEMENT"  # captured, not settled yet: not a fault, not closed
    AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"      # payment: several invoices fit, human picks
    NEEDS_REVIEW = "NEEDS_REVIEW"            # invoice: a candidate of an ambiguous payment
    ON_ACCOUNT = "ON_ACCOUNT"                # payment: from a known client, fits no invoice: credit on account
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"  # payment: names an invoice but is in another currency


PAYMENT_CODES = {Code.DUPLICATE_PAYMENT, Code.UNMATCHED_PAYMENT, Code.AMBIGUOUS_MATCH, Code.ON_ACCOUNT,
                 Code.CURRENCY_MISMATCH}
ESCALATION_CODES = {Code.AMBIGUOUS_MATCH, Code.NEEDS_REVIEW}


@dataclass(frozen=True)
class Link:
    payment_id: str
    invoice_number: str
    amount: Decimal
    method: Method
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Exception_:
    code: Code
    subject: str           # invoice number, or payment id for payment codes
    detail: str
    action: str
    candidates: tuple[str, ...] = ()   # invoices a person can pick from (ambiguous payments)


@dataclass
class CloseResult:
    links: list[Link]
    exceptions: list[Exception_]
    closed: list[str]      # invoice numbers fully closed
    seconds: float = 0.0
    records: int = 0
    fee_inr: Decimal = field(default_factory=lambda: Decimal("0"))
    tax_inr: Decimal = field(default_factory=lambda: Decimal("0"))
    accepted: list[Exception_] = field(default_factory=list)   # signed off by a person
    excluded: list[str] = field(default_factory=list)          # payments marked not revenue
    banked: dict = field(default_factory=dict)                 # settlement id -> the bank line that paid it
