"""The exporter's data folder, and importers for the files they already have.

    data/
      config.json        business name, GSTIN, Letters of Undertaking
      invoices.csv       the books (any invoicing tool's CSV export)
      bank/*.csv         bank statement exports
      fira/*.csv         e-FIRA lists (Razorpay dashboard or bank)
      razorpay/          payments.json, settlements.json, recon.json (closebook sync)
      decisions.jsonl    every human decision, append-only

Importers read headers by meaning, not position: Indian bank exports call the
same column "Narration", "Particulars", "Description" or "Remarks". A file
with no recognisable column is refused with the names that would work, never
guessed at.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional

from .models import BankCredit, Books, Decision, Fira, Invoice, Lut, money
from .tally import DEFAULT_LEDGERS

DECISION_KINDS_FOR_CLOSE = ("link", "not_revenue", "accept", "link_fx")
DECISION_KINDS = DECISION_KINDS_FOR_CLOSE + ("approved", "dismissed", "undo", "lock", "signoff", "sent", "promise")

DEFAULT_CONFIG = {"business": "", "gstin": "", "luts": [],
                  "allow_live_links": False,           # payment links on live keys: off until you say so
                  "tally": dict(DEFAULT_LEDGERS)}      # ledger names in the CA's Tally company

ALIASES = {
    "invoice": {
        "number": ["number", "invoice", "invoice number", "invoice no", "invoice #", "invoice_number", "inv no"],
        "issue_date": ["issue_date", "date", "invoice date", "issue date", "invoice_date", "bill date"],
        "client": ["client", "customer", "customer name", "client name", "bill to", "buyer"],
        "country": ["country", "client country", "customer country", "country code"],
        "currency": ["currency", "ccy", "invoice currency"],
        "amount": ["amount", "total", "invoice value", "invoice amount", "total amount", "grand total"],
    },
    "bank": {
        "date": ["date", "txn date", "transaction date", "value date", "tran date", "posting date"],
        "narration": ["narration", "description", "particulars", "remarks", "transaction remarks", "details"],
        "credit": ["credit", "deposit", "deposits", "credit amount", "cr", "credit(inr)", "deposit amt",
                   "deposit amount", "amount credited"],
        "reference": ["reference", "ref no", "ref no./cheque no.", "chq/ref no", "chq./ref.no.", "utr",
                      "utr number", "cheque/ref no", "reference no", "ref"],
    },
    "rates": {
        "date": ["date", "rate date", "as of", "reference date"],
        "currency": ["currency", "ccy", "currency code"],
        "rate": ["rate", "reference rate", "inr rate", "rate inr", "exchange rate", "inr per unit"],
    },
    "fira": {
        "fira_no": ["fira no", "fira number", "fira_no", "advice no", "advice number", "efira no", "e-fira no"],
        "payment_id": ["payment id", "payment_id", "razorpay payment id", "transaction id", "txn id"],
        "currency": ["currency", "ccy", "foreign currency"],
        "amount": ["amount", "foreign amount", "fcy amount", "amount (fcy)", "remittance amount"],
        "inr_amount": ["inr amount", "amount in inr", "inr", "inr_amount", "amount (inr)", "converted amount"],
        "purpose_code": ["purpose code", "purpose", "purpose_code"],
    },
}
REQUIRED = {
    "invoice": ["number", "issue_date", "client", "currency", "amount"],
    "bank": ["date", "credit"],
    "fira": ["payment_id", "currency", "amount"],
    "rates": ["date", "currency", "rate"],
}

_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%d-%b-%y",
                 "%d/%m/%y", "%d-%m-%y", "%d.%m.%Y", "%d.%m.%y", "%b %d, %Y", "%d %B %Y")
# Indian exports are day first: 05/11/2026 is 5 November. A date that only works month first
# (12/31/2026) is refused rather than guessed.


class ImportError_(ValueError):
    pass


def parse_date(s: str) -> date:
    s = (s or "").strip()
    if re.fullmatch(r"\d{5}(\.0+)?", s) and 30000 <= float(s) <= 60000:   # an Excel serial date
        return date(1899, 12, 30) + timedelta(days=int(float(s)))
    s = re.split(r"[T ](?=\d{1,2}:\d{2})", s)[0].strip()                  # drop a time of day
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    raise ImportError_(f"unrecognised date '{s}'")


def parse_amount(s: str) -> Optional[Decimal]:
    """Indian and common formats: 1,23,456.00 · (1,234.00) · 1234.00 Cr / Dr · Rs. 1,234 · ₹1,234
    · 1.234,56 (European). More than two decimals is refused, not rounded silently."""
    raw = (s or "").strip()
    s = re.sub(r"^(?:rs\.?|inr|₹)\s*", "", raw, flags=re.IGNORECASE).replace("₹", "").strip()
    sign = 1
    m = re.fullmatch(r"(.*?)\s*(cr|dr)\.?", s, flags=re.IGNORECASE)
    if m:
        s, sign = m.group(1).strip(), (-1 if m.group(2).lower() == "dr" else 1)
    if s.startswith("(") and s.endswith(")"):
        s, sign = s[1:-1].strip(), -sign
    if s.startswith("-"):
        s, sign = s[1:].strip(), -sign
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+,\d{1,2}", s):           # 1.234,56
        s = s.replace(".", "").replace(",", ".")
    s = s.replace(",", "").replace(" ", "")
    if s in ("", "-"):
        return None
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        raise ImportError_(f"unrecognised amount '{raw}'")
    if "." in s and len(s.split(".")[1].rstrip("0")) > 2:
        raise ImportError_(f"amount '{raw}' has more than two decimals")
    try:
        v = money(s)
    except InvalidOperation:
        raise ImportError_(f"unrecognised amount '{raw}'")
    if v == 0:
        return None
    if not v.is_finite():
        raise ImportError_(f"unrecognised amount '{s}'")
    return v * sign


_CURRENCY = re.compile(r"^[A-Z]{3}$")


def parse_currency(s: str) -> str:
    c = (s or "").strip().upper()
    if not _CURRENCY.match(c):
        raise ImportError_(f"currency '{s.strip()[:20]}' is not a three-letter code such as USD")
    return c


def _norm_header(h: str) -> str:
    """'Chq./Ref.No.' -> 'chq ref no'; 'Deposit Amount (INR )' -> 'deposit amount inr'."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9#]+", " ", (h or "").lower())).strip()


_UNIT_SUFFIXES = {"inr", "rs", "in inr", "in rs", "usd", "eur", "gbp", "aud", "fcy", "amt", "amount",
                  "inr amt", "rs amt"}


def _columns(kind: str, headers: list[str], name: str) -> dict[str, str]:
    found = {}
    normed = {_norm_header(h): h for h in headers}
    for field, names in ALIASES[kind].items():
        for n in names:                      # exact name first
            if _norm_header(n) in normed:
                found[field] = normed[_norm_header(n)]
                break
        else:                                # then a known name plus a currency suffix, e.g. "(INR)"
            for n in names:
                hit = next((orig for h, orig in normed.items() if h.startswith(_norm_header(n) + " ")
                            and h[len(_norm_header(n)) + 1:] in _UNIT_SUFFIXES), None)
                if hit and hit not in found.values():
                    found[field] = hit
                    break
    missing = [f for f in REQUIRED[kind] if f not in found]
    if missing:
        hint = "; ".join(f"{f}: one of {', '.join(repr(x) for x in ALIASES[kind][f][:4])}" for f in missing)
        raise ImportError_(f"{name}: no column for {', '.join(missing)} ({hint})")
    return found


def _rows(text: str) -> tuple[list[str], list[dict]]:
    # Bank exports often start with account-detail lines; find the header row.
    lines = text.splitlines()
    for k, line in enumerate(lines[:40]):
        cells = [_norm_header(c) for c in next(csv.reader([line]), [])]
        known = {_norm_header(a) for kind in ALIASES.values() for v in kind.values() for a in v}
        if sum(1 for c in cells if c) >= 2 and sum(
                1 for c in cells if c in known or any(c.startswith(k + " ") for k in known)) >= 2:
            reader = csv.DictReader(io.StringIO("\n".join(lines[k:])))
            return list(reader.fieldnames or []), [r for r in reader if any((v or "").strip() for v in r.values())]
    return [], []


def _read(path_or_text, name: str = "") -> tuple[str, str]:
    if isinstance(path_or_text, Path):
        return path_or_text.read_text(encoding="utf-8-sig", errors="replace"), name or path_or_text.name
    return path_or_text.lstrip("﻿"), name or "upload"


def import_invoices(src, name: str = "") -> list[Invoice]:
    text, name = _read(src, name)
    headers, rows = _rows(text)
    c = _columns("invoice", headers, name)
    out = []
    for k, r in enumerate(rows, 2):
        try:
            amt = parse_amount(r[c["amount"]])
            if amt is None:
                continue
            ccy = parse_currency(r[c["currency"]])
            country = ((r.get(c.get("country", ""), "") or "").strip().upper()
                       or ("IN" if ccy == "INR" else "XX"))     # no country column: INR invoices are domestic
            number, client = r[c["number"]].strip(), r[c["client"]].strip()
            if not number or not client:
                raise ImportError_("invoice number and client are required")
            out.append(Invoice(number, parse_date(r[c["issue_date"]]), client,
                               country, parse_currency(r[c["currency"]]), amt))
        except (ImportError_, KeyError) as e:
            raise ImportError_(f"{name} row {k}: {e}")
    seen: dict[str, int] = {}
    for k, i in enumerate(out):
        if i.number in seen:
            raise ImportError_(f"{name}: invoice {i.number} appears twice (rows {seen[i.number] + 2} and {k + 2})")
        seen[i.number] = k
    return out


_UTR = re.compile(r"\b([A-Z0-9]{12,22})\b")


def import_bank(src, name: str = "") -> list[BankCredit]:
    text, name = _read(src, name)
    headers, rows = _rows(text)
    c = _columns("bank", headers, name)
    out = []
    for k, r in enumerate(rows, 2):
        try:
            amt = parse_amount(r.get(c["credit"], ""))
        except ImportError_ as e:
            raise ImportError_(f"{name} row {k}: {e}")
        if amt is None or amt <= 0:
            continue          # debits and blank lines
        narration = (r.get(c.get("narration", ""), "") or "").strip()
        ref = (r.get(c.get("reference", ""), "") or "").strip()
        out.append(BankCredit(parse_date(r[c["date"]]), ref, amt, narration))
    return out


def import_firas(src, name: str = "") -> list[Fira]:
    text, name = _read(src, name)
    headers, rows = _rows(text)
    c = _columns("fira", headers, name)
    out = []
    for k, r in enumerate(rows, 2):
        try:
            amt = parse_amount(r[c["amount"]])
            inr = parse_amount(r.get(c.get("inr_amount", ""), "")) or Decimal("0")
        except ImportError_ as e:
            raise ImportError_(f"{name} row {k}: {e}")
        if amt is None:
            continue
        fno = (r.get(c.get("fira_no", ""), "") or "").strip() or f"FIRA-{r[c['payment_id']].strip()}"
        try:
            cur = parse_currency(r[c["currency"]])
        except ImportError_ as e:
            raise ImportError_(f"{name} row {k}: {e}")
        out.append(Fira(fno, r[c["payment_id"]].strip(), cur, amt, inr,
                        (r.get(c.get("purpose_code", ""), "") or "P0802").strip()))
    return out


def import_rates(src, name: str = "") -> list[tuple[date, str, Decimal]]:
    text, name = _read(src, name)
    headers, rows = _rows(text)
    c = _columns("rates", headers, name)
    out = []
    for k, r in enumerate(rows, 2):
        try:
            raw = (r[c["rate"]] or "").strip().replace(",", "")
            if not re.fullmatch(r"\d+(?:\.\d{1,6})?", raw) or Decimal(raw) <= 0:
                raise ImportError_(f"rate '{raw[:20]}' is not a positive number")
            rate = Decimal(raw)
            out.append((parse_date(r[c["date"]]), parse_currency(r[c["currency"]]), rate))
        except (ImportError_, KeyError) as e:
            raise ImportError_(f"{name} row {k}: {e}")
    return out


# --- the folder -------------------------------------------------------------

class Store:
    def __init__(self, root: Path):
        self.root = Path(root)

    def init(self) -> None:
        for d in ("bank", "fira", "razorpay", "rates"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        if not (self.root / "config.json").exists():
            self.save_config(dict(DEFAULT_CONFIG))

    # config
    def config(self) -> dict:
        p = self.root / "config.json"
        if not p.exists():
            return dict(DEFAULT_CONFIG)
        try:
            return {**DEFAULT_CONFIG, **json.loads(p.read_text(encoding="utf-8"))}
        except ValueError as e:
            raise ImportError_(f"config.json is not valid JSON ({e}); fix it or delete it to start over")

    def save_config(self, cfg: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        from .locks import write_atomic
        write_atomic(self.root / "config.json", json.dumps(cfg, indent=2))

    def luts(self) -> list[Lut]:
        return [Lut(l["arn"], date.fromisoformat(l["from"]), date.fromisoformat(l["to"]))
                for l in self.config().get("luts", [])]

    def add_lut(self, arn: str, start: date, end: date) -> None:
        if end < start:
            raise ValueError("LUT ends before it starts")
        cfg = self.config()
        cfg["luts"] = [l for l in cfg.get("luts", []) if l["arn"] != arn] + \
                      [{"arn": arn, "from": start.isoformat(), "to": end.isoformat()}]
        self.save_config(cfg)

    # files
    def save_upload(self, kind: str, filename: str, data: bytes) -> Path:
        """Validate, then keep a copy. A file that does not import is not kept."""
        text = data.decode("utf-8-sig", errors="replace")
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename or "").name).lstrip(".")[:76] or "upload"
        if not safe.lower().endswith(".csv"):
            safe += ".csv"
        if kind == "invoices":
            import_invoices(text, safe)
            dest = self.root / "invoices.csv"
            if dest.exists():          # the previous invoices are kept, not silently lost
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                (self.root / "previous").mkdir(exist_ok=True)
                dest.replace(self.root / "previous" / f"invoices-{stamp}.csv")
        elif kind in ("bank", "fira", "rates"):
            {"bank": import_bank, "fira": import_firas, "rates": import_rates}[kind](text, safe)
            dest = self.root / kind / safe
        else:
            raise ValueError(kind)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        return dest

    def invoices(self) -> list[Invoice]:
        p = self.root / "invoices.csv"
        return import_invoices(p) if p.exists() else []

    def bank(self) -> list[BankCredit]:
        """Every statement line once, even if the same statement was uploaded under two names."""
        seen, out = set(), []
        for p in sorted((self.root / "bank").glob("*.csv")):
            for b in import_bank(p):
                key = (b.credit_date, b.utr, b.amount, b.narration)
                if key not in seen:
                    seen.add(key)
                    out.append(b)
        return out

    _rates_cache: dict = {}

    def rates(self):
        """Reference rates from data/rates/*.csv (empty if none were added); cached until a file changes."""
        from .rates import RefRates
        files = sorted((self.root / "rates").glob("*.csv"))
        key = (str(self.root), tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in files))
        if key in Store._rates_cache:
            return Store._rates_cache[key]
        r = RefRates()
        for p in files:
            for d, cur, rate in import_rates(p):
                r.add(cur, d, rate)
        r.source = ", ".join(p.name for p in files)
        Store._rates_cache = {key: r.finish()}
        return Store._rates_cache[key]

    def firas(self) -> list[Fira]:
        seen, out = set(), []
        for p in sorted((self.root / "fira").glob("*.csv")):
            for f in import_firas(p):
                if (f.fira_no, f.payment_id) not in seen:
                    seen.add((f.fira_no, f.payment_id))
                    out.append(f)
        return out

    # decisions
    def decisions(self) -> list[Decision]:
        p = self.root / "decisions.jsonl"
        if not p.exists():
            return []
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    d = json.loads(line)
                except ValueError:
                    continue        # a line cut short by a crash mid-write: the decision never completed
                d["invoices"] = tuple(d.get("invoices", ()))
                out.append(Decision(**{k: v for k, v in d.items() if k in Decision.__dataclass_fields__}))
        return out

    def record(self, d: Decision) -> Decision:
        if d.kind not in DECISION_KINDS:
            raise ValueError(d.kind)
        import uuid
        d = Decision(**{**asdict(d), "at": d.at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "id": d.id or uuid.uuid4().hex[:12]})
        self.root.mkdir(parents=True, exist_ok=True)
        p = self.root / "decisions.jsonl"
        lead = "\n" if p.exists() and p.stat().st_size and not p.read_bytes().endswith(b"\n") else ""
        with p.open("a", encoding="utf-8") as f:     # a line cut short by a crash stays on its own line
            f.write(lead + json.dumps({**asdict(d), "invoices": list(d.invoices)}) + "\n")
        return d

    def check_link(self, payment_id: str, invoices: tuple[str, ...], cross_currency: bool = False) -> str:
        """Why a person's link cannot be recorded, or "" if it can: the payment and every invoice
        must exist, and an invoice can only be settled in its own currency."""
        b = self.books()
        p = next((x for x in b.payments if x.payment_id == payment_id), None)
        if p is None:
            return f"No payment {payment_id} in the books."
        inv = {i.number: i for i in b.invoices}
        unknown = [n for n in invoices if n not in inv]
        if unknown:
            return f"No invoice {', '.join(unknown)} in the books."
        other = [n for n in invoices if inv[n].currency != p.currency]
        if cross_currency:
            return "" if len(other) == len(invoices) else "Settles-in-full is for a payment in another currency."
        if other:
            return (f"{payment_id} is in {p.currency}; {', '.join(other)} is in {inv[other[0]].currency}. "
                    "An invoice can only be settled in its own currency.")
        if len(set(invoices)) != len(invoices):
            return "The same invoice is listed twice."
        return ""

    def active_decisions(self) -> list[Decision]:
        """Decisions still in force. An `undo` names the decision it withdraws (`target`); an older
        undo without one withdraws the latest decision on the same thing."""
        live: list[Decision] = []
        for d in self.decisions():
            if d.kind == "undo" and d.target:
                live = [x for x in live if x.id != d.target]
            elif d.kind == "undo":
                key = (d.payment_id, d.code, d.subject)
                for k in range(len(live) - 1, -1, -1):
                    if (live[k].payment_id, live[k].code, live[k].subject) == key:
                        del live[k]
                        break
            else:
                live.append(d)
        return live

    def books(self, as_of: Optional[date] = None) -> Books:
        from .chase import load
        from .ingest import razorpay_from_folder
        pays, attempts, settlements = razorpay_from_folder(self.root / "razorpay")
        return Books(self.invoices(), pays, self.firas(), self.bank(), self.luts(),
                     as_of or date.today(), attempts, settlements,
                     [d for d in self.active_decisions() if d.kind in DECISION_KINDS_FOR_CLOSE],
                     {n: (l.url, l.amount) for n, l in load(self.root).items() if l.open},
                     self.rates(), self.config(), self.active_decisions())


def write_sample(root: Path, seed: int = 7, n: int = 120) -> None:
    """Fill a data folder with a synthetic month, written as the files an exporter would have."""
    from .synth import generate
    b = generate(n, seed).books
    s = Store(root)
    s.init()
    cfg = s.config()
    from .synth import CONTRACT
    cfg.update(razorpay_contract=dict(CONTRACT), refund={"net_itc_inr": "185000.00",
                                                         "adjusted_total_turnover_inr": "36000000.00"})
    cfg.update(business="Sample Exports (synthetic)", luts=[
        {"arn": l.arn, "from": l.valid_from.isoformat(), "to": l.valid_to.isoformat()} for l in b.luts])
    s.save_config(cfg)
    with (root / "invoices.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Invoice Number", "Invoice Date", "Customer Name", "Country", "Currency", "Total"])
        for i in b.invoices:
            w.writerow([i.number, i.issue_date.strftime("%d-%m-%Y"), i.client, i.country, i.currency, f"{i.amount:,.2f}"])
    with (root / "bank" / "statement.csv").open("w", newline="", encoding="utf-8") as f:
        f.write("Account Statement,,,\nAccount No,XXXXXXXX1234,,\n")
        w = csv.writer(f)
        w.writerow(["Txn Date", "Narration", "Chq/Ref No", "Withdrawal Amt", "Deposit Amt"])
        for c in b.bank:
            w.writerow([c.credit_date.strftime("%d/%m/%Y"), c.narration or "NEFT CR RAZORPAY SOFTWARE PVT LTD",
                        c.utr, "", f"{c.amount:,.2f}"])
    with (root / "fira" / "efira.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["FIRA No", "Payment ID", "Currency", "Amount", "INR Amount", "Purpose Code"])
        for x in b.firas:
            w.writerow([x.fira_no, x.payment_id, x.currency, x.amount, x.inr_amount, x.purpose_code])
    items = []
    for p in b.payments:
        items.append({"id": p.payment_id, "status": "captured", "currency": p.currency,
                      "amount": int(p.amount * 100), "base_amount": int(p.amount_inr * 100),
                      "base_currency": "INR", "international": p.currency != "INR",
                      "fee": int(p.fee * 100), "tax": int(p.tax * 100), "amount_refunded": int(p.refunded * 100),
                      "created_at": int(datetime(p.created.year, p.created.month, p.created.day, 12,
                                                 tzinfo=timezone.utc).timestamp()),
                      "notes": {"invoice_number": p.invoice_ref} if p.invoice_ref else {},
                      "closebook_payer": p.payer})
    for a in b.attempts:
        items.append({"id": a.payment_id, "status": "failed", "currency": a.currency,
                      "amount": int(a.amount * 100), "error_reason": a.error_reason,
                      "created_at": int(datetime(a.created.year, a.created.month, a.created.day, 12,
                                                 tzinfo=timezone.utc).timestamp()),
                      "notes": {"invoice_number": a.invoice_ref} if a.invoice_ref else {}})
    recon = [{"entity_id": p.payment_id, "type": "payment", "settlement_id": p.settlement_id,
              "settlement_utr": p.utr} for p in b.payments]
    rz = root / "razorpay"
    (rz / "payments.json").write_text(json.dumps({"items": items}, indent=1), encoding="utf-8")
    (rz / "recon.json").write_text(json.dumps({"items": recon}, indent=1), encoding="utf-8")
    setl = [{"id": x.settlement_id, "entity": "settlement", "amount": int(x.amount * 100), "utr": x.utr,
             "status": "processed", "created_at": int(datetime(x.created.year, x.created.month, x.created.day, 12,
                                                                tzinfo=timezone.utc).timestamp())}
            for x in b.settlements.values()]
    (rz / "settlements.json").write_text(json.dumps({"items": setl}, indent=1), encoding="utf-8")
    (rz / "last_sync.json").write_text(json.dumps({"at": "sample", "from": "2025-01-01", "to": b.as_of.isoformat(),
                                                    "note": "synthetic data written by closebook sample"}),
                                        encoding="utf-8")
    if b.ref_rates:
        with (root / "rates" / "reference.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Date", "Currency", "Rate"])
            for cur, rows in sorted(b.ref_rates.series.items()):
                for d, rate in rows:
                    w.writerow([d.strftime("%d-%m-%Y"), cur, rate])
    (root / "SAMPLE_README.txt").write_text(
        "Synthetic data written by `closebook sample`. Not real payments.\n", encoding="utf-8")
