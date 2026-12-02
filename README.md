# Closebook

**Month-end close for Indian exporters paid through Razorpay.**
Razorpay AI Buildathon · Track 04, AI Finance Controller.

An exporter's month is not closed when the money arrives. It is closed when
four records agree for every invoice:

```
invoice  ↔  Razorpay payment  ↔  e-FIRA  ↔  bank credit (settlement UTR)
```

Closebook links them, checks every link, closes what is proven, and puts
everything else in an exceptions queue with the reason, the evidence and the
next action. When more than one invoice could explain a payment, it does not
guess: it hands that payment to a human.

Then it does the controller's next jobs: it **chases** an unpaid invoice with a
Razorpay payment link (on your click), **forecasts** the cash coming in from each
client's own payment habit, hands the CA **Tally vouchers** and a GSTR-1 draft,
and keeps itself current from **Razorpay webhooks**.

**See it without installing anything:** the read-only demo is published from
this repository with GitHub Pages (`closebook site`, below). To use it on your
own books, run it locally.

## Use it on your own books

```bash
pip install .                                  # Python 3.10+, no dependencies
closebook init                                 # creates ./data (kept out of git)
closebook lut add AD0704260067890 2026-04-01 2027-03-31
closebook import invoices invoices.csv         # Zoho, Tally, Excel exports: columns read by name
closebook import bank statement.csv            # HDFC/ICICI/SBI-style exports, header rows skipped
closebook import fira efira.csv
closebook import rates rbi_reference.csv       # optional: Date, Currency, Rate (INR); for FX and the audit
closebook sync --from 2026-10-01 --to 2026-11-30   # Razorpay, read-only; keys in .env
closebook close -v                             # the queue
closebook chase CB-2611-0042                   # a Razorpay payment link for what is open, in the draft
closebook collect                              # who to chase today, at which stage
closebook web                                  # or do all of it in the browser
closebook pack                                 # the CA pack, with Tally XML
closebook webhook                              # optional: live updates from Razorpay (see below)
```

On Windows, if `closebook` is "not recognized" after install, pip's Scripts
folder is not on PATH: use `python -m closebook ...` instead; every command works
the same way.

Try it without any data: `closebook sample` writes a synthetic month into
`./data`, or `closebook web --demo` runs one in a temporary folder.

**Your decisions feed the next close.** Pick the invoice for an ambiguous
payment, assign an unmatched one, mark a transfer "not revenue", or sign off
an exception your CA has reviewed. Each is appended to
`data/decisions.jsonl`, applied first on the next close (`MANUAL` links are
never second-guessed), and can be undone. Refunds reduce what a payment
settles; a duplicate that has been refunded stops being a duplicate.

**Bank statements without UTRs.** The UTR is looked for in its own column,
then inside the narration. If a statement drops it entirely, a settlement is
matched only on its exact amount, a RAZORPAY narration and a credit inside
five days of the settlement, never on amount alone.

## The scorecard

Seeded synthetic batches with planted defects. The generator writes the
ground truth; the reconciler never reads it. Each synthetic client pays on its
own terms (7 to 45 days, ±5). Reproduce with `python -m closebook scorecard`.

| | 5 seeds × 120 invoices | 3 held-out seeds (101–103) × 500 |
|---|---|---|
| Payments linked to the wrong invoice | **0** | **0** |
| Invoices closed that still had a problem | **0** | **0** |
| Exception precision / recall | 1.00 / 1.00 | 1.00 / 1.00 |
| Exception recall if escalated items count as misses | 0.97 | 0.93 |
| Correct links found (recall) | 87% | 82% |
| Payments escalated as ambiguous | 38 of 499 | 138 of 1,242 |
| Suggested match right (all / high-confidence) | 16 of 38 / 3 of 3 | 47 of 138 / 5 of 5 |
| Cash forecast, next 30 days (precision / recall / INR error) | 0.68 / 0.95 / +6.0% | 0.68 / 0.89 / +1.0% |
| Tally vouchers that do not balance | 0 of 1,421 | 0 of 3,178 |
| Throughput | ~60k–70k records/s | ~37k–39k records/s |

**At scale:** one batch of 5,000 invoices closes in about 2.1 s with **0 wrong
links and 0 false closes**. Recall falls to 62% there, because ten synthetic
clients with 500 invoices each produce many equal amounts, and Closebook
escalates rather than guesses. A test keeps the 3,000-invoice batch at zero
wrong links.

**What the synthetic month contains**, so the numbers mean something: per-client
payment terms; retainer clients billed the same amount; payments covering two or
three invoices; partial, over-, duplicate and refunded payments; card payments in
a person's name; refused international payments; missing and mismatched e-FIRAs;
settlements missing from the bank; a quarter of bank lines printing no UTR (found
by amount, date and narration); a domestic client paying in rupees; an LUT gap;
and invoices issued in the last six weeks that are simply not due yet.

**The honest part.** Recall is not 100% on purpose. Retainer clients billed
the same amount every month, paying without an invoice reference, are
genuinely ambiguous. So is a payment that equals one invoice *and* the sum of
two others. Closebook abstains in both cases (`AMBIGUOUS_MATCH`) and marks the
candidate invoices `NEEDS_REVIEW` instead of chasing the client. Card payments
made in a person's name with no reference are left `UNMATCHED_PAYMENT`.
Escalations are reported, not scored as right. Full per-seed detail:
[`docs/scorecard.md`](docs/scorecard.md).

**The suggested match, honestly.** For an escalated payment Closebook proposes
the likeliest invoice from the client's own payment habit and shows why; a
person clicks. On payments that follow the client's terms it is usually right;
on payments a client made out of order it is usually wrong, because habit
points the other way. Two ambiguous payments competing for the same invoices
are how out-of-order payment looks, so those are marked low confidence. Every
high-confidence suggestion across both sets was right (8 of 8); overall, 63 of
176. That is why it stays a suggestion.

**What Closebook did not resolve on its own** (5 seeds × 120 invoices; every
item is left open for a person, none closed on a guess; full table with the
"wrong" column, all zeros, in [`docs/scorecard.md`](docs/scorecard.md)):

| Left open | Count | Why |
|---|---|---|
| Payments two or more invoices explain equally (`AMBIGUOUS_MATCH`) | 38 of 499 | 20 retainer payments of the same amount with no reference; 13 with no invoice number and a same-amount twin; 5 where more than one set of invoices adds up |
| Clean invoices held, not auto-closed | 44 of 360 | every one is a candidate of those 38 payments; none for any other reason |
| Payments no invoice or client fits (`UNMATCHED_PAYMENT`) | 36 | 21 card payments made in a person's name with no reference; 15 that truly pay no invoice (planted strays) |
| Real problems found and flagged | 285 | unpaid, part-paid, missing or wrong e-FIRA, not in the bank, FEMA overdue, LUT gap, duplicate, blocked: each with the next step |

## What broke while building it

Every item here was found by the scorecard, a test, a review or real Razorpay
test mode, then fixed, and is now kept as a test.

**Caught by the scorecard**, before its numbers were final:

- a combination search that stopped at the first size that fit, and missed a
  second explanation;
- a search window too small for busy clients, and an incomplete candidate list
  for ambiguous payments;
- a name normaliser that turned "B.V." into "b v";
- a generator that read a Python set in hash order, so a "seeded" batch differed
  from one run to the next. Every figure now reproduces exactly;
- payments made before their invoice (advances) linked to an older invoice of the
  same amount. They now link to the invoice raised after them, or escalate.

**Caught by independent reviews** (reviewers probing one layer each with crafted
inputs; most are in `tests_closebook/test_hardening.py` and `test_regressions.py`):

- the combination search looked only at a client's 20 newest open invoices, so
  at 5,000 invoices it made 39 wrong links; it now searches every open invoice
  and abstains if the search cannot finish;
- two legal entities whose names clean up alike ("Acme Ltd", "Acme Inc") could be
  matched by name; that now escalates;
- a bank line without a UTR could pay only one invoice of a settlement; one line
  now pays the whole settlement, refunds are taken off what the bank must show,
  and a UTR must be a whole token in a narration;
- payment dates followed the machine's time zone; they are IST now, and so is the
  sync window;
- a person's second link for a payment lost to the first; the latest wins, Undo
  withdraws exactly the decision it is next to, and a link to an unknown invoice
  or across currencies is refused;
- importers: European decimals, "Cr"/"Dr", "Rs.", Excel serial dates and times are
  read; NaN, more than two decimals, unknown currencies and duplicate invoice
  numbers are refused; a missing country column makes INR invoices domestic;
  replaced invoice files are kept in `previous/`;
- web: a crafted currency could inject markup into a chart (now escaped, with a
  stricter CSP); a damaged data file or an odd client name ("3M India",
  "Das Exports") took a page down (now a readable error, never a crash).
- a locked month could still be changed by undoing an earlier decision in it, or
  by relinking a payment away from one of its invoices; both are refused now;
- an export invoice paid in rupees and confirmed by a person was missing from the
  Tally export and the FX report;
- FX shares of a payment split across invoices did not add up to the paisa;
- the GST refund put an advance in the quarter it was received, not the quarter
  of the export;
- Collections could send a softer reminder after a final notice had gone, and
  scheduled courtesy notes weeks before the due date;
- the close checklist counted every FEMA-overdue invoice ever, not the month's,
  and kept "CA pack built" ticked after the books changed;
- Ask sent "how much did we lose to Razorpay fees?" to the FX answer.

**Caught by real Razorpay test mode** (details in the next section): the fee
already includes GST, so subtracting tax again would have understated income;
and foreign-currency payment links can be created on an account that cannot
accept them, failing only when the client pays.

**Caught by running on more than one Python:** f-strings written for Python 3.12
broke on 3.11. Tests now run on 3.11 and 3.13, and every file is parsed as 3.10.

## What real Razorpay test mode showed (evidence/razorpay/)

Every claim here comes from saved test-mode API output, with personal fields redacted.

1. **`fee` already includes GST.** A ₹25,000 card payment returned
   `fee: 64900, tax: 9900` (paise): ₹550 + 18% GST = ₹649. Subtracting fee *and*
   tax double-counts GST, so Closebook never does.
2. **Foreign-currency links can be created on an account that cannot be paid in
   them.** USD, EUR and GBP payment links were accepted at creation; payment
   then failed with `international_transaction_not_allowed`. An exporter can
   send invoices their clients cannot pay. Closebook flags `PAYMENT_BLOCKED`
   on the invoice, with every refused attempt.
3. **Refused attempts still carry Razorpay's FX.** USD 1,200 came with
   `base_amount` ₹1,09,201.95, a rate of about 91.0. The synthetic USD rate
   is taken from it.
4. **No settlements in test mode yet.** Captured payments show as
   `AWAITING_SETTLEMENT`, not as missing from the bank.
5. **Test mode rate-limits quick successive writes** (HTTP 429). The seed
   script backs off and retries.

## Chase with a Razorpay payment link

For an unpaid invoice (or the balance of a part payment), **Create Razorpay
payment link** in the queue, or `closebook chase INVOICE`, creates a Payment Link
for exactly the open amount and puts it in the client draft. It is the only
thing Closebook ever writes to Razorpay, and only on a person's click:

- **Never twice.** The reference is `<invoice>-<amount in paise>`, and Razorpay
  requires references to be unique. A double click, a retry or a second device
  reuses the link (`GET /v1/payment_links?reference_id=`) instead of making
  another. A cancelled link for the same amount makes way for `…-2`.
- **Never sent.** Razorpay's SMS and email notifications are switched off; the
  draft still needs a person to approve and send it.
- **Closes the loop.** The link carries `notes.invoice_number`, which Razorpay
  copies onto the payment (observed in test mode on `pay_U3y3020PEQ33lF`), so
  the payment matches `REF_EXACT` at the next sync or webhook.
- **No double payment.** When a part payment changes what is open, the old link
  is cancelled at Razorpay before the new one is made, and a draft only ever
  carries a link for exactly the amount open now. A link whose invoice has
  since been paid another way is flagged on the Data tab for cancelling
  (`closebook links` lists them too). A paid link is never marked cancelled.
- **Live keys refused** unless `data/config.json` says `"allow_live_links": true`.
- **Warned before it fails.** If Razorpay has refused international payments on
  the account (`PAYMENT_BLOCKED`), the button says a foreign-currency link will
  fail the same way.

An invoice that is not yet due by the client's own habit is marked "not due
yet" and gets a courtesy note with the link, not a reminder. In the demo the
link is simulated on `pay.example` (a domain reserved for examples) and
labelled as simulated.

![A payment link in the client draft](docs/chase.png)

## Cash forecast

"How much will come in, and when?" For every open amount: the client's median
days to pay (from payments already matched), weighted by the share of its
matured invoices the client paid at all, at the latest rate Razorpay applied
for that currency. It is honest about what it cannot date:

- **Late, no date:** more than 15 days past the client's habit. Real money, but
  any date would be invented, so none is given and it is not counted.
- **Blocked:** Razorpay refused the client's payment; nothing can arrive until
  the account accepts it.
- **Left out:** invoices a pending ambiguous payment may already cover.

It is **backtested** in the scorecard: at each cut-off every later payment is
hidden, the next 30 days are forecast, and the forecast is compared with what
was actually paid (table above). It over-calls single invoices (precision
0.69–0.72), because some clients never pay a given invoice; weighting by each
client's record keeps the rupee total within 5%. Ask "How much cash do we
expect next month?" or "paisa kab aayega?".

## Tally export

The CA pack now includes `tally_vouchers.xml`, `tally_masters.xml` and
`tally_daybook.csv` (the same entries, readable, for review first). Every
captured payment, its fee and its settlement are posted in INR through one
`Razorpay Clearing` ledger:

| Voucher | Debit | Credit |
|---|---|---|
| Journal, payment date | Razorpay Clearing (gross INR) | the client, bill-wise against each invoice, or Razorpay Suspense if not yet placed |
| Journal, payment date | Razorpay Charges (fee before GST) + Input GST on Razorpay Fees | Razorpay Clearing (fee incl. GST) |
| Receipt, bank credit date | Bank (what reached it) | Razorpay Clearing |

So the clearing ledger ends at exactly the money captured, less fees, not yet
seen in the bank: a control figure the scorecard checks on every seed. INR is
what Razorpay converted; the exchange difference against the booking rate is
the CA's to post, and every narration says so. Ledger names are set under
`"tally"` in `data/config.json`. Written to Tally's documented XML import
format (debit: `ISDEEMEDPOSITIVE` Yes, negative amount). Tally does not
de-duplicate, so after the first import export only the new period
(`closebook pack --tally-from 2026-12-01`, or the date field on the CA pack tab).
A refund takes its share back out of Clearing (dated with the payment, since
Razorpay's payment entity does not carry the refund date; the narration says so).

## Razorpay webhooks

`closebook webhook` (port 8766) is a separate, minimal server that answers
`POST /razorpay/webhook` and nothing else, so a tunnel (cloudflared, ngrok) can
give Razorpay a public URL without exposing the books or the web app.

- **Signed:** `X-Razorpay-Signature` must equal HMAC-SHA256 of the raw body with
  `RAZORPAY_WEBHOOK_SECRET` from `.env`, compared in constant time; anything
  else is refused and not stored.
- **Once:** the event id and a hash of the body are recorded, so Razorpay's
  retries, and a replayed body under a new id, are ignored. `sync`, the web app
  and the webhook server share a lock and write files atomically.
- **Never backwards:** events arrive out of order, so a payment never moves back
  from captured to authorized or failed, and refunds only grow.
- **Applied:** `payment.*` and `refund.*` to payments, `settlement.processed` to
  settlements, `payment_link.*` to the link's status. The log keeps event ids
  and outcomes, not bodies (they hold the payer's email and phone).

Which settlement paid which payment comes only from Razorpay's recon report,
so `closebook sync` is still needed for that.

## The controller's month: FX, Razorpay audit, GST refund, collections, close

Five views computed from the same proven close (tabs **Collections**, **Close** and
**FX · Audit · Refund**; files in the CA pack). None of them uses a model.

**Foreign exchange.** With reference rates added (RBI / FBIL, a CSV of date,
currency, INR rate), every realised invoice shows its gain or loss against the
reference rate on the invoice date, split exactly into **market movement** (the
currency moved while the client took time to pay) and **Razorpay's conversion**
(its rate against the reference on the payment day). What is still owed is
valued in rupees at today's rate, with the unrealised gain or loss. A part with
no rate within a week is listed, never estimated. Optional Tally journals post
the gain or loss (`"post_fx": true` under `"tally"`), only if your CA books
invoices at that reference rate. Realised figures are for a period (the quarter
on the Overview and in Ask, the chosen period on the FX tab, the Tally period in
the CA pack). An advance is treated as a non-monetary item, booked at what was
received, so it carries no exchange difference: the Ind AS 21 (Appendix B)
treatment. Most small exporters follow AS 11 rather than Ind AS; confirm the
treatment with your CA.

![FX, the Razorpay audit and the GST refund](docs/controls.png)

**Razorpay audit.** Money to recover, found in Razorpay's own data: fees above
your agreed rate (`"razorpay_contract"` in config; without one, payments well
above your own usual rate), GST on the fee that is not 18%, the average FX
markup against the reference, and settlements that reached the bank later than
expected. Each finding names the payment, so it can be raised with Razorpay.
In the demo, four in a hundred international payments are charged 3.5% instead
of the agreed 3%, and the audit finds exactly those (a test checks it).

**GST refund of ITC under LUT.** A drafted RFD-01 Statement 3 for the quarter:
every export invoice under an LUT, paid in its own currency in the period, with a
matching e-FIRA, is listed with its FIRC; anything short of that is held back with
the reason. Statement 3A applies rule 89(4): turnover of zero-rated supply ×
Net ITC ÷ Adjusted total turnover (the last two from your GST returns, in config),
capped at the Net ITC. Each row shows the two-year filing deadline from the
relevant date: the payment date, or for an advance the invoice date, so an
advance falls in the quarter of the export. A draft for the CA, not a filing.

**Collections.** Every open invoice gets a schedule from the client's own habit:
a courtesy note before it is due, a reminder after, a follow-up at two weeks, a
final notice at a month. "Mark sent" moves it on, so no one gets the same
reminder twice, and a firmer notice already sent is never followed by a softer
one; a promised date pauses it, and a broken promise brings it back.
Anything within 60 days of its FEMA date becomes an **AD-bank extension letter**
instead: the invoice, the amount outstanding, the dated rule, the steps already
taken (reminders, payment link, promises, refused attempts), with the reason and
period left for you to fill in.

**Close the month.** A month selector with month-on-month changes, and a
checklist computed from the books: Razorpay data and the bank statement reach the
month end, every payment of the month is placed, has its e-FIRA and is in the
bank, the month's invoices are under an LUT, no invoice reached its FEMA date in
the month without an AD-bank letter, the CA pack is built, the CA has signed off. **Lock** the month and any later link,
sign-off or exclusion that touches it is refused, in the app and the command line,
until it is unlocked (an undo, kept in the Log). Undoing a decision in a locked
month is refused too, as is relinking a payment away from an invoice in one.

![Collections](docs/collections.png)

![Close the month](docs/close.png)

**More of what real receipts look like.** A payment that arrives before its
invoice is raised links as an **advance** when exactly one invoice fits (and is
escalated when an older invoice fits too). A known client's payment that fits no
invoice is **credit on account** (in Tally, an Advance against the client) rather
than an unknown receipt. A payment in rupees against a dollar invoice is held for
a person (**CURRENCY_MISMATCH**, with the reference-rate equivalent), who can
confirm it settles the invoice in full; Closebook never converts on its own.

**Speed.** The web app closes the books once per state of the data folder and
reuses it for every tab; the queue shows 60 items a page and writes drafts only
for those. On 2,000 invoices the first page takes under a second and every page
after it about 10 ms. A 5,000-invoice close takes about 2 seconds, with 0 wrong
links.

## Exception codes

| Code | Meaning |
|---|---|
| `UNPAID` / `PARTIAL_PAYMENT` / `OVERPAID` | Amount received vs invoiced |
| `PAYMENT_BLOCKED` | The client tried; Razorpay refused |
| `AWAITING_SETTLEMENT` | Captured, not yet settled |
| `FIRA_MISSING` / `FIRA_MISMATCH` | No e-FIRA, or it disagrees with the payment |
| `NOT_IN_BANK` | Settlement UTR not on the statement, or the amount differs |
| `LUT_NOT_IN_FORCE` | Invoice dated outside any Letter of Undertaking |
| `REALISATION_OVERDUE` | Past FEMA's realisation period (dated table, see below) |
| `DUPLICATE_PAYMENT` / `UNMATCHED_PAYMENT` | Payment-level problems |
| `AMBIGUOUS_MATCH` / `NEEDS_REVIEW` | Escalated: Closebook will not guess |
| `ON_ACCOUNT` | A known client paid, but no open invoice fits: credit on account |
| `CURRENCY_MISMATCH` | Paid in another currency than the invoice: a person confirms |

Domestic (INR, country IN) invoices skip the export checks: no FIRA, LUT or FEMA.

## FEMA realisation clock

The period changed four times in twelve months: 9 months, then 15 for
invoices from 13 Nov 2025, 9 again from 5 Jun 2026, and 9 from the invoice
date under the 2026 regulations from 1 Oct 2026. `closebook/rules.py` holds
the dated table with its sources (RBI consolidated pages, read 5 Nov 2026).
Two commencement dates are notification dates, assumed, and an invoice within
30 days of one is marked for the AD bank to confirm. An AD bank may extend
any period. Not legal advice.

## The CA pack

`python -m closebook.pack` (synthetic) or `--live` (test-mode evidence) writes `out/pack/`:

- `summary.md`: the close on one page
- `closed.csv`: invoices proven by all four records, with payment ids, e-FIRA numbers, UTRs
- `exceptions.csv`: the queue, each row with its next action
- `fees_fx.csv`: fee ex-GST, GST, total, the rate Razorpay applied, and the gap to a reference rate
- `gstr1_exports.csv`: **draft** rows in the GSTR-1 offline tool's `exp` sheet layout
  (WOPAY under LUT). Unpaid invoices are left without an INR value: the CA
  applies the valuation rate, Closebook never invents one.
- `tally_vouchers.xml`, `tally_masters.xml`, `tally_daybook.csv`: see Tally export above.
- `fx_gain_loss.csv`, `receivables_inr.csv`, `razorpay_audit.csv`,
  `gst_refund_statement3.csv`, `gst_refund_statement3a.csv`, `adbank_letters.md`,
  `collections.csv`: see the controller's month above.

![The CA pack](docs/pack.png)

## Reproduce

```bash
closebook scorecard                           # the numbers above (add --n 500 --seeds 101,102,103)
python -m pytest tests_closebook              # 196 tests, incl. the zero-wrong-link gate
closebook site --out site                     # the static demo GitHub Pages publishes
python scripts/razorpay_probe.py              # saves redacted test-mode evidence (keys in .env)
python -m closebook.live                      # closes the books in evidence/razorpay/
```

Python 3.10+, standard library only.

## Architecture

![Closebook architecture](docs/architecture.png)

```
Razorpay API (test mode) ──probe──▶ evidence/*.json ──ingest──▶ Books ──close──▶ links + exceptions
invoice CSV ───────────────────────────────────────────────────▲                 │
synthetic generator (with ground truth) ──────────────────────┘                 ├─▶ scorecard
                                                                                 └─▶ CA pack
```

- `closebook/reconcile.py`: named passes, each loose in at most one dimension:
  `REF_EXACT`, `REF_AMOUNT_DIFFERS`, `CLIENT_AMOUNT_WINDOW`,
  `CLIENT_COMBINATION`; abstain on more than one fit; invariant that every
  payment is linked, flagged or unmatched.
- `closebook/ingest.py`: Razorpay JSON → records (paise → rupees, `base_amount`
  for international, failed payments → refused attempts).
- `closebook/synth.py`: the generator and its ground truth.
- `closebook/draft.py`: a follow-up for every exception, addressed to whoever
  can fix it (client, Razorpay support, CA, or you). See below.
- `closebook/store.py`: the data folder, importers (header aliases, preamble
  skipping, Indian number formats), decisions with undo.
- `closebook/sync.py`: paged, read-only Razorpay pull with backoff and merge.
- `closebook/forecast.py`: cash expected in, from client habits, with its backtest.
- `closebook/chase.py`: Razorpay payment links, once per open amount.
- `closebook/tally.py`: vouchers, masters and day book for TallyPrime.
- `closebook/webhook.py`: the signed, idempotent webhook receiver.
- `closebook/site.py`: the read-only static demo for GitHub Pages.
- `closebook/web.py`, `closebook/cli.py`: the two ways to run a month.

## AI drafts, and why no model can put a wrong number in them

Every exception gets a drafted follow-up. Client and Razorpay-support drafts
can be rewritten by a model (`ANTHROPIC_API_KEY` in `.env`; without it,
code-written templates are used). The money path never involves a model:

1. Code builds a ledger of facts per exception: `F1 = USD 1,500.00`, `F2 = 12 Aug 2026`.
2. The model is shown only the **labels** ("invoice amount", "invoice date") and
   writes markers like `{{F1}}`. It never sees an amount or a date from the books.
3. **The number guard** (`closebook/guard.py`, tested against digit
   obfuscation, Hinglish number words and prompt injection) refuses the whole draft if any marker is unknown or the
   remaining text holds a digit in any script, a number word, a ratio or advice.
4. A refused draft is re-asked once with the violations, then replaced by the
   template. Code renders the markers.

`draft.py` adds further checks on top: numerals that are not digits
(Roman `XV`, circled `⓬`, CJK), more number words (Hinglish `dus`,
Devanagari `दो`, "fortnight"), dates and deadlines in words, any web address or
email, Hindi or softer advice ("chahiye", "it would be wise"), and stray braces.
**A model's rewrite must also cite exactly the template's facts, in the
template's order**, so it cannot drop the payment link, swap the amount and the
date, or repeat a figure under another label. Client and payer names from your
CSV are treated as names, never as instructions or markers.

Tested with stubbed models that type each of those (and `USD 150`, full-width
`１５０`, a zero-width-split `1​50`, "one hundred and fifty", "half",
"I recommend", an invented `{{F99}}`, a fake link): all refused. All 1,637
template drafts across 20 synthetic seeds pass the same guard. What the guard cannot catch: a real fact under the
wrong label. Every figure is rendered from a named fact, so that is visible.

Internal notes (to you or the CA) are always templates.

## The web app

`python -m closebook web` (or `--demo`), then http://127.0.0.1:8765.

![The Closebook overview](docs/overview.png)

- **Overview**: close rate, rupees received and fees (in lakhs), what is still
  owed by currency, FEMA status, a written month note, receipts by month, the
  queue by urgency, **cash expected in** (30/60/90 days) with the invoices due
  next, ageing, clients to watch and the FEMA deadline list.
- **Queue**, most urgent first, with filter chips and search. Each item has its
  drafted follow-up, a suggested match where a payment is ambiguous, and the
  actions that resolve it (Link suggested, Link, Not revenue, Create payment
  link, Sign off, Copy / Approve / Dismiss draft).
- **Clients**: invoices, open amount, how many days each client usually takes
  to pay, late invoices, and a status (at risk, paying late, slow payer, on time).
- **Ask**: questions in English or Hinglish, answered from the close (below).
- **Closed**, **Data** (uploads, LUTs, Razorpay sync, payment links, webhooks
  received), **CA pack**, **Log** (with undo).

## Ask your books, and the month note

"How much does Acme owe?", "Acme se kitna mila?", "Who pays late?", "kaun late
hai?", "Which e-FIRAs are missing?", "Where is CB-2601-0001?", "paisa kab
aayega?". Understanding and answering are split so no model can state a figure:
a model (if `ANTHROPIC_API_KEY` is set, in the demo too) only chooses which of
ten computed questions was asked, and for which client or invoice; a reply
naming anything else is discarded for the keyword router. Clients are matched
on their distinctive words ("Acme Inc" and "Acme Global" are told apart, and a
tie is not guessed). A question it cannot place gets the list of what it can
answer, never a guess. Code computes the answer and writes it, with a table. The overview's month note
is built the same way, and a model may only reword it behind the number guard.

Nothing is sent from the page. It listens on 127.0.0.1; on any other host it
serves only the synthetic demo, never real books or keys. Every POST carries a
per-run token, requests naming another Host are refused (so a DNS-rebinding
page cannot drive it), and uploads are capped and validated before they are kept.

**Try the demo**: `python -m closebook web --demo` runs a synthetic month locally; nothing to set up.

**The online demo** is the same app rendered to static pages by `closebook site`
(every in-app link followed, buttons switched off, the CA pack downloadable),
and published by `.github/workflows/pages.yml` once the repository is public.
It never runs on real books: it is built from the synthetic generator.

## Limits, stated plainly

- Test-mode Razorpay produced no settlements yet, so the settlement and UTR
  path is proven on synthetic data and unit tests, not on a real settlement.
- International cards need Razorpay to enable them on the account (KYC and a
  website). Foreign-currency cases are therefore synthetic, in the field
  shapes the real API returned.
- e-FIRA files are imported from CSV. The exact layout of Razorpay's e-FIRA
  export was not available to test against; the importer reads columns by name.
- FEMA dates come from a dated table read on 5 November 2026; an AD bank may
  extend them. GSTR-1 rows are a draft for a CA. None of this is legal or tax advice.
  The period is chosen by the invoice date: an export made before the November
  2025 amendment keeps nine months, even if that period was still running when
  the amendment came in. That is the cautious reading (an earlier warning, never
  a missed one); whether such exports get fifteen months is a question for your
  CA or AD bank.
- The Razorpay audit learns "usual" fees and settlement times from your own
  payments when no contract is given; with only a few payments the threshold
  is loose. Enter the contracted rates in config for exact findings.
- Ask answers only what it can compute; tax payable, TDS, payroll and profit are
  outside Closebook and it says so rather than guessing.
- Approved drafts are copied, not sent. Sending stays with the person.
- Payment-link creation uses the same Razorpay endpoint the seed script used in
  test mode, but `closebook chase` itself was exercised against a stand-in that
  behaves like the documented API, not against Razorpay. Webhooks are tested
  with signed events built the documented way, not received from Razorpay
  through a tunnel. The Tally files follow Tally's documented import format and
  were not imported into a TallyPrime install.
- The cash forecast is an estimate from habits on synthetic clients; its
  backtest numbers say how far to trust it. It needs a client's own history of
  at least two payments, or five across clients, before it uses habits at all.
- FX gain or loss is measured against the reference rate on the invoice date. If
  your CA books invoices at another rate (customs, the bank's TT rate), supply
  those rates as the reference file, or treat the figures as indicative.
- The GST refund statements use the payment date where the e-FIRA date belongs,
  because Razorpay's e-FIRA file as Closebook reads it carries no date; the row
  says so. Net ITC and Adjusted total turnover must come from your returns.
- The AD-bank letter is a draft with blanks for the reason and the period; the
  bank decides, under the current FEMA export regulations.
- The number guard is a strong filter, not a proof: a fact under the wrong label
  inside the right order is still possible, which is why every figure is
  rendered from a named fact and a person approves each message.
