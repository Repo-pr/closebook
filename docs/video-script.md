# Closebook — 5-minute pitch video

Target 4:45, hard stop 5:00. First person: "I built". Record the screen at
1920×1080, browser zoom 110%, terminal font 18 or larger. Every number spoken
below is one the screen shows in that take; if a number on screen differs,
say the one on screen.

Before recording, in two PowerShell windows:

```powershell
cd D:\Closebook
python -m closebook scorecard                 # window 1: run once to warm up, then clear
python -m closebook web --demo                # window 2: leave running, open http://127.0.0.1:8765
```

Close every tab that shows `.env`, keys or your email.

---

## 0:00 – 0:25 · The problem

**Screen:** README top, then `docs/architecture.png`.

> An Indian exporter's month isn't closed when the money arrives. For every
> invoice, four records have to agree: the invoice, the Razorpay payment, the
> e-FIRA that proves the export, and the settlement in the bank. When they
> don't, the GST refund stalls, or the RBI deadline to bring the money home
> passes unnoticed. I built Closebook, an AI finance controller for that month.

## 0:25 – 1:05 · Proof first: the scorecard

**Screen:** window 1, `python -m closebook scorecard`. Let it print.

> Accuracy should be measured, not claimed. So a generator writes a month of
> invoices and payments with problems planted in them, and keeps the answers
> where the reconciler can't see them.

Point at each line as you say it, then scroll to "What Closebook did not resolve":

> Across five batches: zero payments linked to the wrong invoice, zero
> invoices closed that still had a problem, every exception found. Recall is
> eighty-seven percent on purpose: when two invoices could explain a payment,
> Closebook doesn't guess. Thirty-eight of four hundred ninety-nine payments
> went to a person, and the scorecard lists every one it couldn't resolve, and why.

> The cash forecast is backtested the same way: hide every later payment,
> forecast thirty days, compare. The rupee total came within six percent.
> And every Tally voucher balances.

## 1:05 – 1:40 · Real Razorpay findings

**Screen:** `evidence/razorpay/payments.json`, highlight `fee` and `tax`, then
`international_transaction_not_allowed`.

> From my real Razorpay test account: the fee already includes GST, six-forty-nine
> is five-fifty plus ninety-nine, so Closebook never subtracts tax twice. And
> Razorpay let me create dollar, euro and pound payment links on an account that
> can't accept foreign cards; they only fail when the client pays. Closebook
> flags that invoice as payment blocked.

## 1:40 – 2:30 · The month at a glance

**Screen:** browser, Overview. Hover the close-rate ring, the month note, then
the "Cash expected in" card.

> This is the month. The note at the top is written from computed figures; a
> model may reword it, but a number guard refuses any figure it types. Here is
> the cash expected in the next thirty days, from each client's own payment
> habit, at the rate Razorpay actually applied. Invoices far past their habit
> get no date, because any date would be invented.

**Screen:** Queue → "Needs your call", open an item with a suggestion.

> When a payment is ambiguous, Closebook suggests the likeliest invoice from
> the client's habit and shows its working. A person clicks Link.

## 2:30 – 3:15 · Chase, and close the loop

**Screen:** Queue → "Chase clients", open an unpaid invoice, click
**Create Razorpay payment link**. Show the link box and the draft.

> For an unpaid invoice, one click creates a Razorpay payment link for exactly
> what's open, and drops it into the client draft. It's the only thing
> Closebook ever writes to Razorpay. It can't create two links for the same
> amount, even from two devices. Razorpay's own notifications are off, so
> nothing goes to the client until I approve and send it. And the link carries
> the invoice number, so when the client pays, the payment matches itself.

(In the demo the link is simulated on pay.example; say "in the demo it's
simulated".)

## 3:15 – 3:35 · Ask your books

**Screen:** Ask. Type `paisa kab aayega?`, then click "How much does … owe?".

> Ask in English or Hinglish. The model only decides which question I asked;
> code computes the answer. No model states a number at all.

## 3:35 – 4:10 · The controller's checks

**Screen:** "FX · Audit · Refund" tab: the FX card, then the Razorpay audit
list, then the GST refund statement. Then Collections, open the FEMA item and
its AD-bank letter. Then Close: the checklist and the Lock button.

> Every realised invoice shows its exchange gain or loss, split into the market
> move and Razorpay's markup over the reference rate. Every payment's fee is
> checked against the contracted rate and the 18% GST on it; here are the
> overcharges and the settlements that came late, in working days. The GST
> refund on exports is drafted as Statement 3, capped at Net ITC. Collections
> knows what was sent and what was promised, and when an invoice nears its FEMA
> date it writes the letter to the AD bank. When the checklist is green, the CA
> signs off and the month is locked: nothing in it can change without undoing
> the lock.

## 4:10 – 4:40 · For the CA

**Screen:** CA pack → Build the pack now. Open `tally_daybook.csv`, then
`fx_gain_loss.csv` briefly.

> At month end the CA gets a pack: closed invoices with e-FIRA and UTR, the
> exceptions, fees, FX gain and loss, the Razorpay audit, a draft GSTR-1 and
> refund statement, and Tally vouchers, bill-wise against each invoice,
> through one clearing ledger that ends at exactly the money Razorpay holds but
> hasn't paid out. FX uses the reference-rate file you load; where a day has no
> rate, Closebook says so instead of inventing one.

## 4:40 – 5:00 · Live, and close

**Screen:** Data tab, the webhooks card; then the GitHub Pages demo URL.

> With webhooks, payments, refunds and settlements arrive as they happen,
> signed and applied once. You can click through the whole demo online. No
> model touches money, every link is explained, every decision is a person's.
> That's Closebook. Thank you.

---

### Checks before uploading

- [ ] Every figure spoken matches the screen in that take
- [ ] No API keys, `.env` or personal email visible in any frame
- [ ] Under five minutes
- [ ] YouTube: public or unlisted, as the form requires
