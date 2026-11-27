"""The CA pack: what the month close hands to the exporter's chartered accountant.

    python -m closebook.pack                 # synthetic batch, seed 7
    python -m closebook.pack --live          # real test-mode evidence

Writes to out/pack/:
    summary.md          the close in one page
    closed.csv          invoices proven by all four records
    exceptions.csv      the queue, each with its drafted next action
    fees_fx.csv         Razorpay fee (ex-GST, GST, total) and the FX rate applied, per payment
    gstr1_exports.csv   DRAFT rows for GSTR-1 table 6A (exports); the CA confirms
                        the INR valuation rate before filing
    tally_vouchers.xml  payments, fees and settlements as TallyPrime vouchers (see tally.py)
    tally_masters.xml   the ledgers those vouchers use, for a company that lacks them
    tally_daybook.csv   the same entries as a readable day book, for review before import
    fx_gain_loss.csv    per invoice part: booked vs realised INR, split into market and Razorpay markup
    receivables_inr.csv open invoices at today's reference rate, with unrealised gain or loss
    razorpay_audit.csv  fee overcharges, GST on fees, FX markup, late settlements
    gst_refund_statement3.csv / 3a.csv   RFD-01 statements for the refund of ITC under LUT (draft)
    adbank_letters.md   extension requests for invoices past or near their FEMA date
    collections.csv     who to chase, at which stage, and when
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from .models import Books, CloseResult, Code, group_in, money
from .reconcile import close

ROOT = Path(__file__).resolve().parent.parent


def fees_fx_rows(books: Books, ref_rates: dict[str, Decimal] | None = None) -> list[dict]:
    rows = []
    for p in sorted(books.payments, key=lambda p: (p.created, p.payment_id)):
        applied = (p.amount_inr / p.amount).quantize(Decimal("0.0001")) if p.amount else None
        row = {
            "payment_id": p.payment_id, "date": p.created.isoformat(), "currency": p.currency,
            "amount": p.amount, "inr_gross": p.amount_inr,
            "fee_ex_gst": p.fee - p.tax, "gst_on_fee": p.tax, "fee_total": p.fee,
            "fee_pct_incl_gst": (p.fee / p.amount_inr * 100).quantize(Decimal("0.01")) if p.amount_inr else "",
            "rate_applied": applied if p.currency != "INR" else "",
            "reference_rate": "", "fx_gap_inr": "",
        }
        ref = (ref_rates or {}).get(p.currency)
        if ref and p.currency != "INR":
            row["reference_rate"] = ref
            row["fx_gap_inr"] = money((ref - applied) * p.amount)   # positive: received less than reference
        rows.append(row)
    return rows


def gstr1_rows(books: Books, res: CloseResult) -> list[dict]:
    """Draft table 6A rows. Services: no port code or shipping bill.

    The taxable value must be in INR at the rate the CA applies for GST
    valuation; Closebook fills the rate Razorpay applied where a payment exists
    and leaves it blank (with a note) where none does. It never guesses a rate.
    """
    lut_flagged = {e.subject for e in res.exceptions if e.code == Code.LUT_NOT_IN_FORCE}
    paid_inr: dict[str, Decimal] = defaultdict(Decimal)
    pays = {p.payment_id: p for p in books.payments}
    for l in res.links:
        p = pays[l.payment_id]
        if p.amount:
            paid_inr[l.invoice_number] += money(p.amount_inr * l.amount / p.amount)
    rows = []
    for i in sorted(books.invoices, key=lambda i: (i.issue_date, i.number)):
        if not i.is_export:
            continue
        value = paid_inr.get(i.number)
        rows.append({
            "Export Type": "WPAY" if i.number in lut_flagged else "WOPAY",
            "Invoice Number": i.number, "Invoice date": i.issue_date.strftime("%d-%b-%y"),
            "Invoice Value": value if value is not None else "",
            "Port Code": "", "Shipping Bill Number": "", "Shipping Bill Date": "",
            "Rate": 0 if i.number not in lut_flagged else "", "Taxable Value": value if value is not None else "",
            "Cess Amount": "",
            "closebook_note": ("INR at the rate Razorpay applied; confirm valuation rate"
                               if value is not None else "unpaid: CA to value at the applicable rate")
                              + ("; issued outside LUT: IGST may be due" if i.number in lut_flagged else "")
                              + ("; invoice number over 16 characters: the offline tool will reject it"
                                 if len(i.number) > 16 else ""),
        })
    return rows


def _write(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def build(books: Books, out: Path, ref_rates: dict[str, Decimal] | None = None,
          tally_ledgers: dict | None = None, tally_from=None, tally_to=None, config: dict | None = None,
          decisions=(), refund_from=None, refund_to=None) -> CloseResult:
    res = close(books)
    out.mkdir(parents=True, exist_ok=True)
    inv = {i.number: i for i in books.invoices}
    pays = {p.payment_id: p for p in books.payments}
    fira = {f.payment_id: f for f in books.firas}
    by_inv = defaultdict(list)
    for l in res.links:
        by_inv[l.invoice_number].append(l)
    _write(out / "closed.csv", [{
        "invoice": n, "client": inv[n].client, "currency": inv[n].currency, "amount": inv[n].amount,
        "payments": " ".join(l.payment_id for l in by_inv[n]),
        "match": " ".join(sorted({l.method.value for l in by_inv[n]})),
        "fira": " ".join(fira[l.payment_id].fira_no for l in by_inv[n] if l.payment_id in fira),
        "utr": " ".join(sorted({pays[l.payment_id].utr for l in by_inv[n]})),
    } for n in res.closed])
    _write(out / "exceptions.csv", [{"code": e.code.value, "subject": e.subject, "detail": e.detail,
                                     "next_action": e.action}
                                    for e in sorted(res.exceptions, key=lambda e: (e.code.value, e.subject))])
    fees = fees_fx_rows(books, ref_rates)
    _write(out / "fees_fx.csv", fees)
    _write(out / "gstr1_exports.csv", gstr1_rows(books, res))
    cfg = config or {}
    from . import adbank, audit, collect, fx, refund
    fxr = fx.report(books, res, tally_to or books.as_of, tally_from)   # the same period as the Tally export
    _write(out / "fx_gain_loss.csv", fx.rows(fxr))
    _write(out / "receivables_inr.csv", [{"invoice": o.invoice, "client": o.client, "currency": o.currency,
                                          "open": o.amount, "booked_rate": o.booked_rate,
                                          "reference_rate_today": o.today_rate, "inr_today": o.inr_today,
                                          "unrealised_gain_loss_inr": o.unrealised} for o in fxr.open])
    aud = audit.run(books, res, cfg.get("razorpay_contract"))
    _write(out / "razorpay_audit.csv", audit.rows(aud))
    rf = refund.build(books, res, refund_from, refund_to, cfg)
    _write(out / "gst_refund_statement3.csv", refund.statement3(rf))
    _write(out / "gst_refund_statement3a.csv", [refund.statement3a(rf)])
    letters = adbank.all_letters(books, res, cfg, decisions)
    (out / "adbank_letters.md").write_text(
        "\n\n---\n\n".join(f"## {n}\n\n{t}" for n, t in letters) or "No invoice needs an extension.\n",
        encoding="utf-8")
    sched = collect.schedule(books, res, decisions)
    _write(out / "collections.csv", [{"invoice": x.invoice, "client": x.client, "open": f"{x.currency} {x.open}",
                                      "due_by_habit": x.due.isoformat(), "days_late": x.days_late,
                                      "stage": x.stage, "next_action_on": x.action_on.isoformat(),
                                      "action": x.action, "last_sent": x.last_sent} for x in sched])
    from . import tally
    tally_to = tally_to or books.as_of
    vs = tally.write(books, res, out, tally_ledgers, tally_from, tally_to)
    upto = tally.vouchers(books, res, tally_ledgers, None, tally_to)       # the control is on the balance
    suspense = sum(1 for v in vs for e in v.entries if e.amount < 0
                   and e.ledger == {**tally.DEFAULT_LEDGERS, **(tally_ledgers or {})}["suspense"])
    period = f"{tally_from} to {tally_to}" if tally_from else f"up to {tally_to}"

    q = Counter(e.code.value for e in res.exceptions)
    fee_total = sum((r["fee_total"] for r in fees), Decimal("0"))
    gst_total = sum((r["gst_on_fee"] for r in fees), Decimal("0"))
    gap = sum((r["fx_gap_inr"] for r in fees if r["fx_gap_inr"] != ""), Decimal("0"))
    lines = [
        f"# Month close — as of {books.as_of}", "",
        f"- Invoices: {len(books.invoices)} · closed: {len(res.closed)} · with open items: "
        f"{len({e.subject for e in res.exceptions if e.subject in inv})} "
        f"({len(res.exceptions)} items in the queue, payments included)",
        f"- Payments: {len(books.payments)} captured · {len(books.attempts)} refused attempts",
        f"- Razorpay fees: INR {group_in(fee_total)} including INR {group_in(gst_total)} GST (claimable as input tax credit, "
        f"if registered — CA to confirm)",
    ]
    if ref_rates:
        lines.append(f"- FX: INR {group_in(gap)} received below the reference rates supplied")
    lines += [f"- Tally: {len(vs)} vouchers dated {period} in tally_vouchers.xml (import each period once; "
              f"Tally does not de-duplicate). Razorpay Clearing stands at INR "
              f"{group_in(tally.clearing_balance(upto, tally_ledgers))} on {tally_to}: money captured, less fees "
              f"and refunds, not yet seen in the bank",
              ] + ([f"- {suspense} receipt(s) posted wholly or partly to Razorpay Suspense, to move to the client "
                    f"once placed on an invoice (ambiguous, unmatched, duplicate, overpaid or refunded)"]
                   if suspense else [])
    if fxr.realised:
        def gl(x):
            return f"{'gain' if x >= 0 else 'loss'} of INR {group_in(abs(x))}"
        lines.append(f"- FX on invoices realised {'from ' + str(tally_from) + ' ' if tally_from else ''}"
                     f"up to {tally_to or books.as_of}: {gl(fxr.gain)} (market movement: {gl(fxr.total('market'))}; "
                     f"Razorpay conversion: {gl(fxr.total('markup'))}), "
                     f"against the reference rate on each invoice date ({fxr.source or 'reference rates'})")
        lines.append(f"- Receivables at today's reference rate: INR {group_in(fxr.receivable_inr)} "
                     f"(unrealised {gl(fxr.unrealised)})")
    lines.append(f"- Razorpay audit: {len(aud.findings)} finding(s); overcharged fees INR "
                 f"{group_in(aud.total('overcharge') + aud.total('above_usual'))} incl. GST; "
                 f"{aud.count('late_settlement')} late settlement(s) (razorpay_audit.csv)")
    lines.append(f"- GST refund {rf.start} to {rf.end}: {len(rf.rows)} eligible invoice(s), turnover INR "
                 f"{group_in(rf.turnover)}" + (f", refund INR {group_in(rf.amount)}" if rf.amount is not None
                                              else "; enter Net ITC and Adjusted total turnover to compute it")
                 + f"; {len(rf.held)} held back (gst_refund_statement3.csv)")
    lines.append(f"- {len(letters)} AD-bank extension letter(s) in adbank_letters.md; "
                 f"{sum(1 for x in sched if x.today)} collection action(s) due (collections.csv)")
    lines += ["", "## Exception queue", "", "| Code | Count |", "|---|---|"]
    lines += [f"| {c} | {n} |" for c, n in sorted(q.items())]
    lines += ["", "GSTR-1 rows are a draft for the CA: the INR valuation rate is theirs to confirm.",
              "FEMA dates come from a dated table read on 5 November 2026; an AD bank may extend them."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--out", default=str(ROOT / "out" / "pack"))
    a = ap.parse_args()
    if a.live:
        from .ingest import books_from_evidence
        from .live import DEMO_LUT
        books = books_from_evidence(ROOT / "evidence" / "razorpay",
                                    ROOT / "examples" / "invoices_test_mode.csv", luts=DEMO_LUT)
        ref = None
    else:
        from .synth import RATES, generate
        books = generate(a.n, a.seed).books
        ref = RATES   # the generator's mid rates stand in for a reference rate
    res = build(books, Path(a.out), ref)
    print((Path(a.out) / "summary.md").read_text(encoding="utf-8"))
    print(f"Wrote {a.out}: closed={len(res.closed)} exceptions={len(res.exceptions)}")


if __name__ == "__main__":
    main()
