# Closebook scorecard — 5 seeds × 120 invoices

| Metric | Mean | Worst seed |
|---|---|---|
| Match precision | 1.0 | 1.0 |
| Match recall | 0.869 | 0.786 |
| Exception precision | 1.0 | 1.0 |
| Exception recall | 1.0 | 1.0 |
| Exception recall, escalated items counted as misses | 0.969 | 0.952 |
| Records / second | 94533.4 | 54590 |

**Wrong automatic links (all seeds):** 0  
**Invoices closed that should not have been:** 0  
**Auto-closed:** 316 of 360 truly clean invoices  
**Payments escalated to a human (ambiguous, not guessed):** 38 of 499

**Suggested match for escalated payments:** right 16 of 38; marked high-confidence 3, of which right 3. Suggestions are shown to a person, never applied.

**Cash forecast, backtested** (20 cut-offs: every payment after the cut-off hidden, then the next 30 days compared): of 184 invoices forecast to be paid, 125 were (precision 0.679); of 131 actually paid, 125 were forecast (recall 0.954); INR forecast vs actual +6.0%.

**Tally export:** 1421 vouchers, 0 unbalanced; Razorpay Clearing equals captured-less-fees-not-yet-banked in 5 of 5 seeds.

## What Closebook did not resolve on its own

Every item below was left open for a person, on purpose. None was closed on a guess.

| Exception | Raised | Planted, and found | On items also held for a person (not scored) | Wrong | What it means | Who resolves it |
|---|---|---|---|---|---|---|
| `UNPAID` | 103 | 103 | 0 | 0 | not paid yet | Collections chases it |
| `NEEDS_REVIEW` | 61 | n/a: a judgment call | 61 | n/a | an invoice an ambiguous payment may settle | held until that payment is decided |
| `AMBIGUOUS_MATCH` | 38 | n/a: a judgment call | 38 | n/a | a payment two or more invoices explain equally | a person picks; a suggestion is shown |
| `UNMATCHED_PAYMENT` | 36 | 36 | 0 | 0 | a payment no invoice or client fits | a person says what it is |
| `PARTIAL_PAYMENT` | 36 | 36 | 0 | 0 | paid in part | chase the balance or accept a short payment |
| `FIRA_MISMATCH` | 22 | 22 | 0 | 0 | e-FIRA does not match the payment | ask for a corrected e-FIRA |
| `LUT_NOT_IN_FORCE` | 22 | 15 | 7 | 0 | no LUT in force on the invoice date | file the LUT or pay IGST |
| `FIRA_MISSING` | 22 | 22 | 0 | 0 | paid, no e-FIRA yet | ask Razorpay or the bank for it |
| `NOT_IN_BANK` | 15 | 15 | 0 | 0 | settlement not seen in the bank | check the bank statement |
| `REALISATION_OVERDUE` | 15 | 15 | 0 | 0 | past the FEMA realisation date | AD-bank extension letter |
| `OVERPAID` | 15 | 15 | 0 | 0 | paid more than invoiced | refund or keep as credit |
| `DUPLICATE_PAYMENT` | 13 | 13 | 0 | 0 | the same invoice paid twice | refund the extra payment |
| `PAYMENT_BLOCKED` | 12 | 11 | 1 | 0 | client tried to pay, Razorpay refused | enable international payments |
| `CURRENCY_MISMATCH` | 6 | 6 | 0 | 0 | an export invoice paid in rupees | a person confirms the link |
| `ON_ACCOUNT` | 4 | 4 | 0 | 0 | a known client paid with no open invoice to fit | keep as credit on account |

**Why 38 payments went to a person** (the planted case each one truly was):

- 20 × a client on a fixed retainer: same amount every month, no reference
- 13 × no invoice number in the payment, and another invoice of the same amount
- 5 × one payment for several invoices, with more than one set that adds up

**Clean invoices not auto-closed:** 44 of 360. 44 were held because a payment that may settle them went to a person; none for any other reason.

## Honest misses (every seed)

None: no wrong link, false alarm or missed exception on any seed.



# Held-out seeds 101–103 × 500 invoices

| Metric | Mean | Worst seed |
|---|---|---|
| Match precision | 1.0 | 1.0 |
| Match recall | 0.821 | 0.81 |
| Exception precision | 1.0 | 1.0 |
| Exception recall | 1.0 | 1.0 |
| Exception recall, escalated items counted as misses | 0.931 | 0.92 |
| Records / second | 56768 | 52974 |

**Wrong automatic links (all seeds):** 0  
**Invoices closed that should not have been:** 0  
**Auto-closed:** 757 of 932 truly clean invoices  
**Payments escalated to a human (ambiguous, not guessed):** 138 of 1242

**Suggested match for escalated payments:** right 47 of 138; marked high-confidence 5, of which right 5. Suggestions are shown to a person, never applied.

**Cash forecast, backtested** (12 cut-offs: every payment after the cut-off hidden, then the next 30 days compared): of 395 invoices forecast to be paid, 270 were (precision 0.684); of 303 actually paid, 270 were forecast (recall 0.891); INR forecast vs actual +1.0%.

**Tally export:** 3178 vouchers, 0 unbalanced; Razorpay Clearing equals captured-less-fees-not-yet-banked in 3 of 3 seeds.

## What Closebook did not resolve on its own

Every item below was left open for a person, on purpose. None was closed on a guess.

| Exception | Raised | Planted, and found | On items also held for a person (not scored) | Wrong | What it means | Who resolves it |
|---|---|---|---|---|---|---|
| `NEEDS_REVIEW` | 245 | n/a: a judgment call | 245 | n/a | an invoice an ambiguous payment may settle | held until that payment is decided |
| `UNPAID` | 227 | 227 | 0 | 0 | not paid yet | Collections chases it |
| `AMBIGUOUS_MATCH` | 138 | n/a: a judgment call | 138 | n/a | a payment two or more invoices explain equally | a person picks; a suggestion is shown |
| `UNMATCHED_PAYMENT` | 88 | 88 | 0 | 0 | a payment no invoice or client fits | a person says what it is |
| `LUT_NOT_IN_FORCE` | 80 | 64 | 16 | 0 | no LUT in force on the invoice date | file the LUT or pay IGST |
| `PARTIAL_PAYMENT` | 68 | 68 | 0 | 0 | paid in part | chase the balance or accept a short payment |
| `FIRA_MISSING` | 51 | 51 | 0 | 0 | paid, no e-FIRA yet | ask Razorpay or the bank for it |
| `FIRA_MISMATCH` | 45 | 45 | 0 | 0 | e-FIRA does not match the payment | ask for a corrected e-FIRA |
| `NOT_IN_BANK` | 42 | 42 | 0 | 0 | settlement not seen in the bank | check the bank statement |
| `PAYMENT_BLOCKED` | 41 | 28 | 13 | 0 | client tried to pay, Razorpay refused | enable international payments |
| `REALISATION_OVERDUE` | 36 | 36 | 0 | 0 | past the FEMA realisation date | AD-bank extension letter |
| `DUPLICATE_PAYMENT` | 31 | 31 | 0 | 0 | the same invoice paid twice | refund the extra payment |
| `ON_ACCOUNT` | 26 | 26 | 0 | 0 | a known client paid with no open invoice to fit | keep as credit on account |
| `OVERPAID` | 23 | 23 | 0 | 0 | paid more than invoiced | refund or keep as credit |
| `CURRENCY_MISMATCH` | 16 | 16 | 0 | 0 | an export invoice paid in rupees | a person confirms the link |

**Why 138 payments went to a person** (the planted case each one truly was):

- 70 × a client on a fixed retainer: same amount every month, no reference
- 42 × no invoice number in the payment, and another invoice of the same amount
- 22 × one payment for several invoices, with more than one set that adds up
- 4 × paid before an invoice was raised

**Clean invoices not auto-closed:** 175 of 932. 175 were held because a payment that may settle them went to a person; none for any other reason.

## Honest misses (every seed)

None: no wrong link, false alarm or missed exception on any seed.

