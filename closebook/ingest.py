"""Turn Razorpay API responses and the exporter's invoice CSV into Books.

Field mapping, checked against real test-mode output (evidence/razorpay/):

    amount, fee, tax        paise -> rupees / minor -> major units
    fee                     includes GST; tax is the GST part (649 = 550 + 99)
    base_amount             INR value Razorpay applies to an international payment
    notes.invoice_number    the exporter's invoice reference, when tagged
    status == "captured"    a payment; "failed" with an error_reason -> an Attempt
    settlement_id / UTR     not on the payment entity; filled from the
                            settlement recon API when settlements exist
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .models import Attempt, BankCredit, Books, Fira, Invoice, Lut, Payment, Settlement, money

# Razorpay amounts are in the currency's smallest unit (ISO 4217 exponent).
_ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "ISK", "UGX", "XAF", "XOF", "PYG"}
_THREE_DECIMAL = {"KWD", "BHD", "OMR", "JOD", "TND", "IQD", "LYD"}
IST = timezone(timedelta(hours=5, minutes=30))


def _major(minor_units, currency: str) -> Decimal:
    if minor_units is None:
        return Decimal("0")
    d = Decimal(int(minor_units))
    if currency in _ZERO_DECIMAL:
        return money(d)
    if currency in _THREE_DECIMAL:
        return (d / 1000).quantize(Decimal("0.001"))
    return money(d / 100)


def _day(ts: int) -> date:
    """Razorpay timestamps are Unix seconds; the books are kept in IST, whatever the machine's zone."""
    return datetime.fromtimestamp(ts, tz=IST).date()


def _body(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw.get("body", raw)


def _payer(p: dict) -> str:
    """Who paid, as far as Razorpay says: the exporter's own tag, else the card name."""
    notes = p.get("notes") or {}
    card = p.get("card") or {}
    name = notes.get("client") or p.get("closebook_payer") or card.get("name") or ""
    return "" if name == "[redacted]" else name


def payments_from_api(payments_json: Path, recon_json: Path | None = None) -> tuple[list[Payment], list[Attempt]]:
    settled: dict[str, tuple[str, str]] = {}
    if recon_json and recon_json.exists():
        for row in _body(recon_json).get("items", []):
            if row.get("type") == "payment" and row.get("settlement_id"):
                settled[row["entity_id"]] = (row["settlement_id"], row.get("settlement_utr") or "")
    seen: set[str] = set()

    pays, attempts = [], []
    for p in _body(payments_json).get("items", []):
        if not isinstance(p, dict) or not all(p.get(k) is not None for k in ("id", "currency", "amount", "created_at")):
            continue             # an incomplete entity (never from Razorpay itself) is not booked
        if p["id"] in seen:      # pages can overlap when a sync is re-run
            continue
        seen.add(p["id"])
        cur = p["currency"]
        ref = (p.get("notes") or {}).get("invoice_number")
        if p.get("status") in ("captured", "refunded"):   # a fully refunded payment was still received
            inr = _major(p["amount"], cur) if cur == "INR" else _major(p.get("base_amount"), "INR")
            sid, utr = settled.get(p["id"], ("", ""))
            pays.append(Payment(
                p["id"], _day(p["created_at"]), _payer(p),
                cur, _major(p["amount"], cur), inr,
                _major(p.get("fee"), "INR"), _major(p.get("tax"), "INR"),
                sid, utr, ref, _major(p.get("amount_refunded") or 0, cur)))
        elif p.get("status") == "failed":
            attempts.append(Attempt(
                p["id"], _day(p["created_at"]), cur, _major(p["amount"], cur), ref,
                p.get("error_reason") or "unknown", p.get("error_description") or "",
                _major(p.get("base_amount"), "INR") if p.get("base_amount") else None))
    return pays, attempts


def settlements_from_api(path: Path) -> dict[str, Settlement]:
    if not path.exists():
        return {}
    return {s["id"]: Settlement(s["id"], _major(s.get("amount"), "INR"), s.get("utr") or "",
                                _day(s["created_at"]))
            for s in _body(path).get("items", []) if s.get("id")}


def razorpay_from_folder(folder: Path) -> tuple[list[Payment], list[Attempt], dict[str, Settlement]]:
    """Read what `closebook sync` (or the probe) saved."""
    pj = folder / "payments.json"
    if not pj.exists():
        return [], [], settlements_from_api(folder / "settlements.json")
    recon = folder / "recon.json"
    if not recon.exists():
        recon = folder / "recon_this_month.json"
    pays, attempts = payments_from_api(pj, recon)
    return pays, attempts, settlements_from_api(folder / "settlements.json")


def invoices_from_csv(path: Path) -> list[Invoice]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [Invoice(r["number"].strip(), date.fromisoformat(r["issue_date"].strip()), r["client"].strip(),
                        r["country"].strip().upper(), r["currency"].strip().upper(), money(r["amount"]))
                for r in csv.DictReader(f)]


def books_from_evidence(evidence: Path, invoices_csv: Path, as_of: date | None = None,
                        luts: list[Lut] | None = None, firas: list[Fira] | None = None,
                        bank: list[BankCredit] | None = None) -> Books:
    pays, attempts = payments_from_api(evidence / "payments.json", evidence / "recon_this_month.json")
    return Books(invoices_from_csv(invoices_csv), pays, firas or [], bank or [], luts or [],
                 as_of or date.today(), attempts)
