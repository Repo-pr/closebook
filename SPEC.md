# Closebook — spec

**Month-end close for Indian exporters paid through Razorpay.**
Razorpay AI Buildathon, Track 4 (AI Finance Controller).

## The loop

One finance-ops loop, closed end to end: **export receivables reconciliation**.
For every export invoice in a period, Closebook proves four records agree:

```
invoice (exporter's books)
   ↔ Razorpay payment      (settlement recon API: amount, currency, fee, tax, settlement_id, UTR)
   ↔ e-FIRA                (Razorpay issues one per international transaction)
   ↔ bank credit           (settlement UTR on the bank statement)
```

An invoice is **closed** only when all four agree. Everything else lands in the
exceptions queue with a reason code, the evidence, and a drafted next action.

## Inputs

| Source | Shape | Real-world origin |
|---|---|---|
| Invoices | number, date, client, country, currency, amount, LUT in force? | Exporter's books / CSV |
| Razorpay rows | payment_id, created_at, currency, amount, amount_inr, fee, tax, settlement_id, utr, notes.invoice_number (often missing), payer name | `GET /v1/settlements/recon/combined` (test mode) |
| e-FIRAs | fira_no, payment_id, currency, amount, inr_amount, purpose code | Razorpay dashboard (per transaction) |
| Bank credits | date, UTR, amount | Bank statement CSV |
| LUT | ARN, valid_from, valid_to | GST portal |

All amounts are `Decimal`. No floats anywhere money is touched.

## Matching passes (deterministic, named, in order)

The rule: **loose in at most one dimension at a time.**

1. `REF_EXACT` — payment notes carry the invoice number; amount and currency equal.
2. `REF_AMOUNT_DIFFERS` — invoice number matches, same currency, amount differs
   (partial or overpaid; flagged, never silently absorbed). A second full
   payment against an already-paid invoice is a `DUPLICATE_PAYMENT`.
3. `CLIENT_AMOUNT_WINDOW` — no reference; same currency, exact amount, payer
   matches client (normalised), paid within 120 days of the invoice.
4. `CLIENT_COMBINATION` — no reference; same payer and currency; the payment
   equals the sum of 2–4 open invoices of that client (bounded search).
5. Anything left is `UNMATCHED_PAYMENT`.

Invariant checked every run: every payment is either allocated or unmatched —
`sum(allocated) + sum(unmatched) == sum(payments)` per currency.

## Exception codes (per invoice unless noted)

| Code | Meaning | Drafted action |
|---|---|---|
| `UNPAID` | No payment found | Reminder to client |
| `REALISATION_OVERDUE` | Unpaid past FEMA's 9-month realisation period | Escalate; flag for AD bank extension |
| `PARTIAL_PAYMENT` | Paid less than invoiced | Ask client for balance |
| `OVERPAID` | Paid more than invoiced | Confirm refund or credit note |
| `FIRA_MISSING` | No e-FIRA for the payment | Fetch from Razorpay dashboard |
| `FIRA_MISMATCH` | e-FIRA amount/currency differs from payment | Raise with Razorpay support |
| `NOT_IN_BANK` | Settlement UTR not on bank statement | Check settlement status / bank |
| `LUT_NOT_IN_FORCE` | Invoice dated outside LUT validity, issued without IGST | CA review: IGST liability |
| `DUPLICATE_PAYMENT` (payment) | Same invoice paid twice | Refund duplicate |
| `UNMATCHED_PAYMENT` (payment) | Payment fits no invoice | Human assigns |

## The scorecard (Razorpay's execution bar)

Generated on a **seeded synthetic batch of ≥120 invoices** whose ground truth
is written by the generator, never read by the reconciler.

- **Throughput** — records processed per second, wall clock.
- **Match accuracy** — precision and recall of payment→invoice links.
- **Exception accuracy** — precision and recall per exception code.
- **Close rate** — share of invoices closed automatically.
- **Honest exceptions list** — every item the agent could not resolve, with why.
- Run on **several seeds**, report the spread, not a best run.

## Where AI sits (not in the money path)

- The model **drafts** the follow-up for each exception and answers questions
  about the close. A number guard checks every draft: any figure in a model answer
  must trace to a computed fact, or the answer is refused.
- Write actions (sending a reminder, marking closed) need a human click and
  are written to an audit trail. The only write to Razorpay is a payment link,
  created on a click, for exactly the open amount, with notifications off.
- Forecasts come from code (client habits), never a model, and are backtested.

## Build order

1. Synthetic generator with ground truth  ✓
2. Reconciler (passes + checks)           ✓
3. Scorecard + CLI                         ✓
4. Razorpay test-mode ingest               ✓ (payments; settlements pending in test mode)
5. Fee/FX per payment, CA pack, GSTR-1 draft ✓
6. Drafted follow-ups behind the number guard ✓
7. Web view + audit log ✓ · architecture diagram ✓ · video: to do
8. Overview, suggested match, Ask (English/Hinglish), month note ✓
9. Cash forecast from client habits, backtested in the scorecard ✓
10. Chase with a Razorpay payment link (one per open amount, on a click) ✓
11. Tally vouchers in the CA pack, clearing ledger as a control figure ✓
12. Signed, idempotent Razorpay webhooks on a separate server ✓
13. Read-only static demo for GitHub Pages ✓

## Lessons from earlier hackathons

- Rivals had a CA view, a calendar, a monthly close, fee/FX per payment and
  multi-source ledgers. Closebook covers those inside one loop instead of
  as separate features.
- Lead with the measured scorecard, not the feature list.
- Every API claim backed by saved test-mode output.
