# Closebook scorecard — 5 seeds × 120 invoices

| Metric | Mean | Worst seed |
|---|---|---|
| Match precision | 1.0 | 1.0 |
| Match recall | 0.869 | 0.786 |
| Exception precision | 1.0 | 1.0 |
| Exception recall | 1.0 | 1.0 |
| Exception recall, escalated items counted as misses | 0.969 | 0.952 |
| Records / second | 61500.4 | 49509 |

**Wrong automatic links (all seeds):** 0  
**Invoices closed that should not have been:** 0  
**Auto-closed:** 316 of 360 truly clean invoices  
**Payments escalated to a human (ambiguous, not guessed):** 38 of 499

**Suggested match for escalated payments:** right 16 of 38; marked high-confidence 3, of which right 3. Suggestions are shown to a person, never applied.

**Cash forecast, backtested** (20 cut-offs: every payment after the cut-off hidden, then the next 30 days compared): of 184 invoices forecast to be paid, 125 were (precision 0.679); of 131 actually paid, 125 were forecast (recall 0.954); INR forecast vs actual +6.0%.

**Tally export:** 1421 vouchers, 0 unbalanced; Razorpay Clearing equals captured-less-fees-not-yet-banked in 5 of 5 seeds.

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
| Records / second | 34209 | 27311 |

**Wrong automatic links (all seeds):** 0  
**Invoices closed that should not have been:** 0  
**Auto-closed:** 757 of 932 truly clean invoices  
**Payments escalated to a human (ambiguous, not guessed):** 138 of 1242

**Suggested match for escalated payments:** right 47 of 138; marked high-confidence 5, of which right 5. Suggestions are shown to a person, never applied.

**Cash forecast, backtested** (12 cut-offs: every payment after the cut-off hidden, then the next 30 days compared): of 395 invoices forecast to be paid, 270 were (precision 0.684); of 303 actually paid, 270 were forecast (recall 0.891); INR forecast vs actual +1.0%.

**Tally export:** 3178 vouchers, 0 unbalanced; Razorpay Clearing equals captured-less-fees-not-yet-banked in 3 of 3 seeds.

## Honest misses (every seed)

None: no wrong link, false alarm or missed exception on any seed.

