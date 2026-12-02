"""Score a close against the generator's ground truth.

Usage:  python -m closebook.scorecard [--n 120] [--seeds 1,2,3,4,5]
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from datetime import date

from .forecast import Backtest, backtest
from .models import ESCALATION_CODES, Code, CloseResult
from .reconcile import close
from .suggest import suggestions
from .synth import Batch, generate


def _pr(pred: set, true: set) -> tuple[float, float, int, int, int]:
    tp = len(pred & true)
    p = tp / len(pred) if pred else 1.0
    r = tp / len(true) if true else 1.0
    return p, r, tp, len(pred - true), len(true - pred)


def score(batch: Batch, res: CloseResult) -> dict:
    t = batch.truth
    pred_links = {(l.payment_id, l.invoice_number) for l in res.links}
    lp, lr, ltp, lfp, lfn = _pr(pred_links, t.links)
    escalated = {e.subject for e in res.exceptions if e.code in ESCALATION_CODES}
    # Escalations are a human's call: their subjects are reported, not scored right or wrong.
    pred_codes = {(e.code.value, e.subject) for e in res.exceptions
                  if e.code not in ESCALATION_CODES and e.subject not in escalated}
    true_codes = {x for x in t.codes if x[1] not in escalated}
    per_code = {}
    for c in Code:
        if c in ESCALATION_CODES:
            continue
        pp = {x for x in pred_codes if x[0] == c.value}
        tt = {x for x in true_codes if x[0] == c.value}
        if pp or tt:
            p, r, tp, fp, fn = _pr(pp, tt)
            per_code[c.value] = {"precision": round(p, 3), "recall": round(r, 3),
                                 "tp": tp, "fp": fp, "fn": fn}
    ep, er, *_ = _pr(pred_codes, true_codes)
    # The same, without setting escalated items aside: a truth code on an escalated invoice counts
    # as missed unless Closebook raised it anyway. Reported next to the headline, not instead of it.
    pred_all = {(e.code.value, e.subject) for e in res.exceptions if e.code not in ESCALATION_CODES}
    _, er_all, *_ = _pr(pred_all, set(t.codes))
    truly_clean = {i.number for i in batch.books.invoices} - {s for _, s in t.codes}
    wrong_links = sorted(pred_links - t.links)
    sug = {"total": 0, "right": 0, "high": 0, "high_right": 0}
    for pid, sg in suggestions(batch.books, res).items():
        ok = tuple(sorted(sg.invoices)) == tuple(sorted(i for p, i in t.links if p == pid))
        sug["total"] += 1
        sug["right"] += ok
        if sg.confidence == "high":
            sug["high"] += 1
            sug["high_right"] += ok
    # What Closebook left for a person, and why. For each escalated payment, the planted scenario
    # of the invoice(s) it truly paid; for each truly clean invoice not auto-closed, what held it.
    why = Counter()
    for e in res.exceptions:
        if e.code is Code.AMBIGUOUS_MATCH:
            truly = sorted(i for p, i in t.links if p == e.subject)
            why[t.scenario.get(truly[0], "?") if truly else "pays no invoice"] += 1
    held_by = {e.subject for e in res.exceptions if e.code is Code.NEEDS_REVIEW}
    held_by |= {c for e in res.exceptions if e.code is Code.AMBIGUOUS_MATCH for c in e.candidates}
    other = Counter(e.code.value for e in res.exceptions if e.subject in truly_clean and e.subject not in res.closed
                    and e.code not in ESCALATION_CODES)
    clean_open = truly_clean - set(res.closed)
    return {
        "suggestions": sug,
        "escalated_why": dict(why),
        "held_codes": dict(Counter(e.code.value for e in res.exceptions
                                   if e.code not in ESCALATION_CODES and e.subject in escalated)),
        "clean_open": {"total": len(clean_open), "held_by_escalation": len(clean_open & held_by),
                       "other": dict(other)},
        "invoices": len(batch.books.invoices),
        "payments": len(batch.books.payments),
        "records": res.records,
        "seconds": round(res.seconds, 4),
        "records_per_second": round(res.records / res.seconds) if res.seconds else None,
        "links": {"precision": round(lp, 3), "recall": round(lr, 3), "tp": ltp, "fp": lfp, "fn": lfn},
        "exceptions": {"precision": round(ep, 3), "recall": round(er, 3), "recall_incl_escalated": round(er_all, 3),
                       "by_code": per_code},
        "escalated_payments": sum(e.code == Code.AMBIGUOUS_MATCH for e in res.exceptions),
        "escalated_invoices": sum(e.code == Code.NEEDS_REVIEW for e in res.exceptions),
        "auto_closed": len(res.closed),
        "truly_clean": len(truly_clean),
        "closed_but_not_clean": sorted(set(res.closed) - truly_clean),
        "wrong_links": [
            {"payment": pid, "linked_to": inv,
             "truly_for": sorted(i for p, i in batch.truth.links if p == pid),
             "scenario": batch.truth.scenario.get(inv)}
            for pid, inv in wrong_links],
        "exception_queue": Counter(e.code.value for e in res.exceptions),
        "fee_inr": str(res.fee_inr), "gst_on_fee_inr": str(res.tax_inr),
    }


# Forecast backtest: at each cut-off, hide every later payment, forecast 30 days, compare.
CUTOFFS = [date(2026, 5, 31), date(2026, 6, 30), date(2026, 7, 31), date(2026, 8, 31)]


def run(n: int, seeds: list[int]) -> dict:
    from .tally import clearing_balance, vouchers
    runs, bt = [], Backtest()
    tally = {"vouchers": 0, "unbalanced": 0, "clearing_mismatch": 0}
    for s in seeds:
        b = generate(n, s)
        res = close(b.books)
        runs.append({"seed": s, **score(b, res)})
        backtest(b.books, CUTOFFS, into=bt)
        vs = vouchers(b.books, res)
        tally["vouchers"] += len(vs)
        tally["unbalanced"] += sum(not v.balanced for v in vs)
        held = sum((p.amount_inr - p.fee - (p.amount_inr * p.refunded / p.amount if p.refunded else 0)
                    for p in b.books.payments if p.settlement_id not in res.banked), type(res.fee_inr)(0))
        tally["clearing_mismatch"] += abs(clearing_balance(vs) - held) > type(held)("0.05")
    agg = lambda f: {"mean": round(statistics.mean(f(r) for r in runs), 3),  # noqa: E731
                     "min": round(min(f(r) for r in runs), 3)}
    return {
        "n": n, "seeds": seeds,
        "link_precision": agg(lambda r: r["links"]["precision"]),
        "link_recall": agg(lambda r: r["links"]["recall"]),
        "exception_precision": agg(lambda r: r["exceptions"]["precision"]),
        "exception_recall": agg(lambda r: r["exceptions"]["recall"]),
        "exception_recall_all": agg(lambda r: r["exceptions"]["recall_incl_escalated"]),
        "records_per_second": agg(lambda r: r["records_per_second"]),
        "false_closes": sum(len(r["closed_but_not_clean"]) for r in runs),
        "wrong_links": sum(r["links"]["fp"] for r in runs),
        "escalated_payments": sum(r["escalated_payments"] for r in runs),
        "payments": sum(r["payments"] for r in runs),
        "auto_closed": sum(r["auto_closed"] for r in runs),
        "truly_clean": sum(r["truly_clean"] for r in runs),
        "escalated_why": dict(sum((Counter(r["escalated_why"]) for r in runs), Counter())),
        "clean_open": {"total": sum(r["clean_open"]["total"] for r in runs),
                       "held_by_escalation": sum(r["clean_open"]["held_by_escalation"] for r in runs),
                       "other": dict(sum((Counter(r["clean_open"]["other"]) for r in runs), Counter()))},
        "held_codes": dict(sum((Counter(r["held_codes"]) for r in runs), Counter())),
        "queue": dict(sum((Counter(r["exception_queue"]) for r in runs), Counter())),
        "found": {c: sum(r["exceptions"]["by_code"].get(c, {}).get("tp", 0) for r in runs)
                  for c in {c for r in runs for c in r["exceptions"]["by_code"]}},
        "suggestions": {k: sum(r["suggestions"][k] for r in runs)
                        for k in ("total", "right", "high", "high_right")},
        "forecast": {"cutoffs": bt.cutoffs, "predicted": bt.predicted, "actual": bt.actual, "hits": bt.hits,
                     "precision": round(bt.precision, 3), "recall": round(bt.recall, 3),
                     "amount_error": round(bt.amount_error, 3)},
        "tally": tally,
        "runs": runs,
    }


def markdown(rep: dict) -> str:
    out = [f"# Closebook scorecard — {len(rep['seeds'])} seeds × {rep['n']} invoices\n",
           "| Metric | Mean | Worst seed |", "|---|---|---|"]
    for k, label in [("link_precision", "Match precision"), ("link_recall", "Match recall"),
                     ("exception_precision", "Exception precision"),
                     ("exception_recall", "Exception recall"),
                     ("exception_recall_all", "Exception recall, escalated items counted as misses"),
                     ("records_per_second", "Records / second")]:
        out.append(f"| {label} | {rep[k]['mean']} | {rep[k]['min']} |")
    out.append(f"\n**Wrong automatic links (all seeds):** {rep['wrong_links']}  ")
    out.append(f"**Invoices closed that should not have been:** {rep['false_closes']}  ")
    out.append(f"**Auto-closed:** {rep['auto_closed']} of {rep['truly_clean']} truly clean invoices  ")
    out.append(f"**Payments escalated to a human (ambiguous, not guessed):** "
               f"{rep['escalated_payments']} of {rep['payments']}\n")
    s = rep["suggestions"]
    if s["total"]:
        out.append(f"**Suggested match for escalated payments:** right {s['right']} of {s['total']}; "
                   f"marked high-confidence {s['high']}, of which right {s['high_right']}. "
                   "Suggestions are shown to a person, never applied.\n")
    f = rep["forecast"]
    out.append(f"**Cash forecast, backtested** ({f['cutoffs']} cut-offs: every payment after the cut-off hidden, "
               f"then the next 30 days compared): of {f['predicted']} invoices forecast to be paid, {f['hits']} were "
               f"(precision {f['precision']}); of {f['actual']} actually paid, {f['hits']} were forecast "
               f"(recall {f['recall']}); INR forecast vs actual {f['amount_error']:+.1%}.\n")
    t = rep["tally"]
    out.append(f"**Tally export:** {t['vouchers']} vouchers, {t['unbalanced']} unbalanced; Razorpay Clearing "
               f"equals captured-less-fees-not-yet-banked in {len(rep['seeds']) - t['clearing_mismatch']} of "
               f"{len(rep['seeds'])} seeds.\n")
    out += unresolved(rep)
    out.append("## Honest misses (every seed)\n")
    n_before = len(out)
    for r in rep["runs"]:
        for w in r["wrong_links"]:
            out.append(f"- seed {r['seed']}: `{w['payment']}` linked to {w['linked_to']}, "
                       f"truly for {', '.join(w['truly_for']) or 'nothing'} ({w['scenario']})")
        for code, m in r["exceptions"]["by_code"].items():
            if m["fp"] or m["fn"]:
                out.append(f"- seed {r['seed']}: {code} — {m['fp']} false alarm(s), {m['fn']} missed")
    if len(out) == n_before:
        out.append("None: no wrong link, false alarm or missed exception on any seed.")
    return "\n".join(out) + "\n"


SCENARIO_WORDS = {
    "combined": "one payment for several invoices, with more than one set that adds up",
    "retainer_swap": "a client on a fixed retainer: same amount every month, no reference",
    "clean_noref": "no invoice number in the payment, and another invoice of the same amount",
    "clean_ref": "an invoice number in the payment, but it fits another invoice equally",
    "partial": "a part-payment that more than one invoice could explain",
    "advance": "paid before an invoice was raised",
    "recent": "a recent invoice with a same-amount older one open",
    "pays no invoice": "a payment that settles no invoice (duplicate or credit on account)",
}
QUEUE_WORDS = {
    "AMBIGUOUS_MATCH": ("a payment two or more invoices explain equally", "a person picks; a suggestion is shown"),
    "NEEDS_REVIEW": ("an invoice an ambiguous payment may settle", "held until that payment is decided"),
    "UNPAID": ("not paid yet", "Collections chases it"),
    "PARTIAL_PAYMENT": ("paid in part", "chase the balance or accept a short payment"),
    "OVERPAID": ("paid more than invoiced", "refund or keep as credit"),
    "DUPLICATE_PAYMENT": ("the same invoice paid twice", "refund the extra payment"),
    "FIRA_MISSING": ("paid, no e-FIRA yet", "ask Razorpay or the bank for it"),
    "FIRA_MISMATCH": ("e-FIRA does not match the payment", "ask for a corrected e-FIRA"),
    "NOT_IN_BANK": ("settlement not seen in the bank", "check the bank statement"),
    "AWAITING_SETTLEMENT": ("paid, Razorpay has not settled yet", "wait; nothing to do"),
    "REALISATION_OVERDUE": ("past the FEMA realisation date", "AD-bank extension letter"),
    "LUT_NOT_IN_FORCE": ("no LUT in force on the invoice date", "file the LUT or pay IGST"),
    "PAYMENT_BLOCKED": ("client tried to pay, Razorpay refused", "enable international payments"),
    "UNMATCHED_PAYMENT": ("a payment no invoice or client fits", "a person says what it is"),
    "ON_ACCOUNT": ("a known client paid with no open invoice to fit", "keep as credit on account"),
    "CURRENCY_MISMATCH": ("an export invoice paid in rupees", "a person confirms the link"),
}


def unresolved(rep: dict) -> list[str]:
    """The honest exception list: everything Closebook left open, and why."""
    out = ["## What Closebook did not resolve on its own\n",
           "Every item below was left open for a person, on purpose. None was closed on a guess.\n",
           "| Exception | Raised | Planted, and found | On items also held for a person (not scored) "
           "| Wrong | What it means | Who resolves it |",
           "|---|---|---|---|---|---|---|"]
    for code, n in sorted(rep["queue"].items(), key=lambda kv: -kv[1]):
        what, who = QUEUE_WORDS.get(code, (code, ""))
        found = rep["found"].get(code)
        held = rep["held_codes"].get(code, 0)
        if found is None:
            out.append(f"| `{code}` | {n} | n/a: a judgment call | {n} | n/a | {what} | {who} |")
        else:
            out.append(f"| `{code}` | {n} | {found} | {held} | {n - found - held} | {what} | {who} |")
    out.append("")
    w = rep["escalated_why"]
    if w:
        out.append(f"**Why {sum(w.values())} payments went to a person** (the planted case each one truly was):\n")
        out += [f"- {n} × {SCENARIO_WORDS.get(k, k)}" for k, n in sorted(w.items(), key=lambda kv: -kv[1])]
        out.append("")
    c = rep["clean_open"]
    rest = sum(c["other"].values())
    out.append(f"**Clean invoices not auto-closed:** {c['total']} of {rep['truly_clean']}. "
               f"{c['held_by_escalation']} were held because a payment that may settle them went to a person"
               + (f"; {rest} for other reasons ({', '.join(f'{k} {v}' for k, v in c['other'].items())})." if rest
                  else "; none for any other reason.") + "\n")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--seeds", default="1,2,3,4,5")
    ap.add_argument("--out", default="out")
    a = ap.parse_args()
    rep = run(a.n, [int(s) for s in a.seeds.split(",")])
    Path(a.out).mkdir(exist_ok=True)
    Path(a.out, "scorecard.json").write_text(json.dumps(rep, indent=2, default=str))
    md = markdown(rep)
    Path(a.out, "scorecard.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
