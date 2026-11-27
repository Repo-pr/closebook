"""Tally export: the close as vouchers a CA can import into TallyPrime.

Every captured payment, its fee and its settlement become three entries in INR,
through one clearing ledger, so the clearing balance is exactly the money
Razorpay holds but has not paid out yet:

    Journal  (payment date)     Dr Razorpay Clearing        gross INR
                                Cr <client>                 per invoice, bill-wise (Agst Ref)
                                   or Cr Razorpay Suspense  a payment not yet placed on an invoice
    Journal  (payment date)     Dr Razorpay Charges         fee before GST
                                Dr Input GST on Razorpay Fees
                                Cr Razorpay Clearing        fee including GST
    Journal  (payment date)     Dr Razorpay Suspense        a refund: the share the receipt left
                                Cr Razorpay Clearing        unplaced goes back out of Clearing
    Receipt  (bank credit date) Dr <bank>                   what reached the bank
                                Cr Razorpay Clearing        (only settlements found on the statement)

Razorpay Clearing sits under Current Assets, so the payment and fee entries are
Journals (Tally keeps Receipt vouchers for cash and bank on the debit side);
only the settlement, where the bank is debited, is a Receipt.

INR is what Razorpay reported (base_amount); Closebook never applies a rate of its
own. The difference between that and the INR at which each invoice was booked is
exchange gain or loss, which depends on the booking rate in the CA's books: it is
left to the CA and said so in every narration.

Tally's XML convention: a debit is ISDEEMEDPOSITIVE Yes with a negative AMOUNT,
a credit is No with a positive AMOUNT; each voucher sums to zero. Ledger names
come from data/config.json "tally" and can be changed to match the CA's chart.
Written to the format in Tally's integration documentation; import once per
period, since Tally does not de-duplicate vouchers on import.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from .models import Books, CloseResult, money
from .reconcile import norm

DEFAULT_LEDGERS = {
    "company": "",                                  # blank: Tally imports into the company that is open
    "clearing": "Razorpay Clearing",
    "suspense": "Razorpay Suspense",
    "charges": "Razorpay Charges",
    "gst": "Input GST on Razorpay Fees",
    "bank": "Bank",
    "fx": "Foreign Exchange Gain/Loss",
    "post_fx": False,     # true: post FX gain/loss against the reference rate on the invoice date
}
GROUPS = {"clearing": "Current Assets", "suspense": "Suspense A/c", "charges": "Indirect Expenses",
          "gst": "Duties & Taxes", "bank": "Bank Accounts", "fx": "Indirect Incomes"}
FX_NOTE = "INR as converted by Razorpay; exchange difference against the booking rate to be posted by the CA"


@dataclass
class Entry:
    ledger: str
    amount: Decimal            # positive = debit, negative = credit (accounting sign)
    bills: list[tuple[str, Decimal]] = field(default_factory=list)   # (invoice, credit amount)
    party: bool = False


@dataclass
class Voucher:
    vtype: str                 # Journal (payment, fee) or Receipt (settlement into the bank)
    number: str
    day: date
    narration: str
    entries: list[Entry]

    @property
    def balanced(self) -> bool:
        return sum((e.amount for e in self.entries), Decimal("0")) == 0


def _split(total: Decimal, parts: list[Decimal]) -> list[Decimal]:
    """Split an INR total in proportion to parts, to the paisa, summing exactly to total."""
    whole = sum(parts, Decimal("0"))
    out = [money(total * p / whole) for p in parts]
    out[-1] += total - sum(out, Decimal("0"))
    return out


def vouchers(books: Books, res: CloseResult, ledgers: dict | None = None,
             start: date | None = None, end: date | None = None) -> list[Voucher]:
    """Vouchers dated start..end (both optional). Export each period once: Tally does not de-duplicate."""
    vs = _all_vouchers(books, res, {**DEFAULT_LEDGERS, **(ledgers or {})})
    return [v for v in vs if (start is None or v.day >= start) and (end is None or v.day <= end)]


def _all_vouchers(books: Books, res: CloseResult, L: dict) -> list[Voucher]:
    inv = {i.number: i for i in books.invoices}
    links = defaultdict(list)
    for l in res.links:
        links[l.payment_id].append(l)
    excluded = set(res.excluded)
    on_account = {e.subject: e for e in res.exceptions if e.code.value == "ON_ACCOUNT"}
    client_of = {}
    for i in books.invoices:
        client_of.setdefault(norm(i.client), i.client)
    out: list[Voucher] = []
    for p in sorted(books.payments, key=lambda p: (p.created, p.payment_id)):
        gross = p.amount_inr
        ls = links.get(p.payment_id, [])
        credits: list[Entry] = []
        if ls and p.amount:
            linked = sum((l.amount for l in ls), Decimal("0"))
            if any(inv[l.invoice_number].currency != p.currency for l in ls):
                placed = money(gross * p.net / p.amount)   # a person confirmed it settles these in full
            else:
                placed = money(gross * min(linked, p.amount) / p.amount)
            by_client: dict[str, list] = defaultdict(list)
            for l in ls:
                by_client[inv[l.invoice_number].client].append(l)
            shares = _split(placed, [sum((l.amount for l in v), Decimal("0")) for v in by_client.values()])
            for (client, cl), share in zip(by_client.items(), shares):
                bills = list(zip([l.invoice_number for l in cl], _split(share, [l.amount for l in cl])))
                credits.append(Entry(client, -share, bills, party=True))
            if gross - placed:
                credits.append(Entry(L["suspense"], -(gross - placed)))
            what = f"against {', '.join(l.invoice_number for l in ls)}"
        elif p.payment_id in on_account and norm(p.payer) in client_of:
            # a known client's money with no invoice yet: credit to the client as an advance
            credits.append(Entry(client_of[norm(p.payer)], -gross, [(p.payment_id, gross, "Advance")], party=True))
            what = "received on account (no invoice yet)"
        else:
            credits.append(Entry(L["suspense"], -gross))
            what = ("refunded in full" if p.net <= 0 else
                    "marked not revenue in Closebook" if p.payment_id in excluded
                    else "not yet placed on an invoice")
        rate = f" at {(p.amount_inr / p.amount).quantize(Decimal('0.0001'))}" if p.currency != "INR" and p.amount else ""
        out.append(Voucher("Journal", f"CB/R/{p.payment_id}", p.created,
                           f"Razorpay {p.payment_id}: {p.currency} {p.amount}{rate} {what}. "
                           + (FX_NOTE if p.currency != "INR" else "Domestic payment"),
                           [Entry(L["clearing"], gross)] + credits))
        if p.fee:
            out.append(Voucher("Journal", f"CB/F/{p.payment_id}", p.created,
                               f"Razorpay fee on {p.payment_id}, including GST (GST input credit subject to CA review)",
                               [Entry(L["charges"], p.fee - p.tax)] + ([Entry(L["gst"], p.tax)] if p.tax else [])
                               + [Entry(L["clearing"], -p.fee)]))
        if p.refunded and p.amount:
            # The receipt left the refunded share in Suspense (links cover only what was kept); the
            # refund takes it back out of Clearing. Razorpay's refund date is not on the payment, so
            # the payment date is used and said so.
            back = money(gross * min(p.refunded, p.amount) / p.amount)
            if back:
                out.append(Voucher("Journal", f"CB/RF/{p.payment_id}", p.created,
                                   f"Refund of {p.currency} {p.refunded} on {p.payment_id} (dated with the payment; "
                                   "the CA may move it to the refund date)",
                                   [Entry(L["suspense"], back), Entry(L["clearing"], -back)]))
    # Optional: exchange gain or loss, when the invoices were booked at the reference rate on their date
    # (set "post_fx": true under "tally" only if that is how your CA books them).
    if L.get("post_fx") and books.ref_rates:
        from .fx import report
        for r in report(books, res).realised:
            g = money(r.gain)
            if not g:
                continue
            bill = [(r.invoice, -g)]          # bills carry credit amounts: a debit is negative
            entries = ([Entry(r.client, g, bill, party=True), Entry(L["fx"], -g)] if g > 0 else
                       [Entry(L["fx"], -g), Entry(r.client, g, bill, party=True)])
            out.append(Voucher("Journal", f"CB/FX/{r.payment_id}/{r.invoice}", r.paid,
                               f"Exchange {'gain' if g > 0 else 'loss'} on {r.invoice}: booked at {r.booked_rate}, "
                               f"realised at {r.applied_rate} ({r.currency} {r.amount})", entries))
    # settlements that reached the bank: the line the close found for each (by UTR, or by amount,
    # date and narration when the statement prints no UTR)
    for sid, b in sorted(res.banked.items(), key=lambda kv: (kv[1].credit_date, kv[0])):
        utr = next((p.utr for p in books.payments if p.settlement_id == sid), "") or b.utr
        out.append(Voucher("Receipt", f"CB/S/{sid}", b.credit_date,
                           f"Razorpay settlement {sid}" + (f", UTR {utr}" if utr else ", matched on amount and date"),
                           [Entry(L["bank"], b.amount), Entry(L["clearing"], -b.amount)]))
    return sorted(out, key=lambda v: (v.day, v.number))


def _amt(x: Decimal) -> str:
    return f"{-x:.2f}"          # Tally: debit negative, credit positive


def _sub(parent, tag, text) -> ET.Element:
    el = ET.SubElement(parent, tag)
    el.text = text
    return el


def _envelope(report: str, company: str) -> tuple[ET.Element, ET.Element]:
    env = ET.Element("ENVELOPE")
    _sub(ET.SubElement(env, "HEADER"), "TALLYREQUEST", "Import Data")
    imp = ET.SubElement(ET.SubElement(env, "BODY"), "IMPORTDATA")
    desc = ET.SubElement(imp, "REQUESTDESC")
    _sub(desc, "REPORTNAME", report)
    if company:
        _sub(ET.SubElement(desc, "STATICVARIABLES"), "SVCURRENTCOMPANY", company)
    return env, ET.SubElement(imp, "REQUESTDATA")


def vouchers_xml(vs: list[Voucher], company: str = "") -> bytes:
    env, data = _envelope("Vouchers", company)
    for v in vs:
        if not v.balanced:
            raise ValueError(f"{v.number} does not balance")
        msg = ET.SubElement(data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        x = ET.SubElement(msg, "VOUCHER", {"VCHTYPE": v.vtype, "ACTION": "Create"})
        _sub(x, "DATE", f"{v.day:%Y%m%d}")
        _sub(x, "EFFECTIVEDATE", f"{v.day:%Y%m%d}")
        _sub(x, "VOUCHERTYPENAME", v.vtype)
        _sub(x, "VOUCHERNUMBER", v.number)
        party = next((e.ledger for e in v.entries if e.party), "")
        if party:
            _sub(x, "PARTYLEDGERNAME", party)
        _sub(x, "NARRATION", v.narration)
        for e in v.entries:
            le = ET.SubElement(x, "ALLLEDGERENTRIES.LIST")
            _sub(le, "LEDGERNAME", e.ledger)
            _sub(le, "ISDEEMEDPOSITIVE", "Yes" if e.amount > 0 else "No")
            if e.party:
                _sub(le, "ISPARTYLEDGER", "Yes")
            _sub(le, "AMOUNT", _amt(e.amount))
            for bill in e.bills:
                ba = ET.SubElement(le, "BILLALLOCATIONS.LIST")
                _sub(ba, "NAME", bill[0])
                _sub(ba, "BILLTYPE", bill[2] if len(bill) > 2 else "Agst Ref")
                _sub(ba, "AMOUNT", _amt(-bill[1]))
    ET.indent(env)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(env, encoding="utf-8")


def masters_xml(vs: list[Voucher], ledgers: dict | None = None) -> bytes:
    """Ledgers the vouchers use, for a company that does not have them yet."""
    L = {**DEFAULT_LEDGERS, **(ledgers or {})}
    env, data = _envelope("All Masters", L["company"])
    names: dict[str, str] = {}
    for v in vs:
        for e in v.entries:
            if e.party:
                names[e.ledger] = "Sundry Debtors"
    for key, group in GROUPS.items():
        names[L[key]] = group
    for name, group in sorted(names.items()):
        msg = ET.SubElement(data, "TALLYMESSAGE", {"xmlns:UDF": "TallyUDF"})
        led = ET.SubElement(msg, "LEDGER", {"NAME": name, "ACTION": "Create"})
        nl = ET.SubElement(led, "NAME.LIST")
        _sub(nl, "NAME", name)
        _sub(led, "PARENT", group)
        if group == "Sundry Debtors":
            _sub(led, "ISBILLWISEON", "Yes")
    ET.indent(env)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(env, encoding="utf-8")


def daybook_rows(vs: list[Voucher]) -> list[dict]:
    rows = []
    for v in vs:
        for e in v.entries:
            rows.append({"date": v.day.isoformat(), "voucher_type": v.vtype, "voucher_no": v.number,
                         "ledger": e.ledger, "debit": e.amount if e.amount > 0 else "",
                         "credit": -e.amount if e.amount < 0 else "",
                         "bills": " ".join(f"{b[0]}:{b[1]}" for b in e.bills), "narration": v.narration})
    return rows


def clearing_balance(vs: list[Voucher], ledgers: dict | None = None) -> Decimal:
    """Money captured, less fees, not yet seen in the bank: the control figure for the CA."""
    name = {**DEFAULT_LEDGERS, **(ledgers or {})}["clearing"]
    return sum((e.amount for v in vs for e in v.entries if e.ledger == name), Decimal("0"))


def write(books: Books, res: CloseResult, out: Path, ledgers: dict | None = None,
          start: date | None = None, end: date | None = None) -> list[Voucher]:
    """Write the period's vouchers (default: everything up to the as-of date)."""
    L = {**DEFAULT_LEDGERS, **(ledgers or {})}
    vs = vouchers(books, res, L, start, end or books.as_of)
    (out / "tally_vouchers.xml").write_bytes(vouchers_xml(vs, L["company"]))
    (out / "tally_masters.xml").write_bytes(masters_xml(vs, L))
    rows = daybook_rows(vs)
    with (out / "tally_daybook.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["date"])
        w.writeheader()
        w.writerows(rows)
    return vs
