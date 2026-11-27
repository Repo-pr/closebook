"""Reference exchange rates: the yardstick for FX gain or loss and for Razorpay's FX markup.

Closebook never invents a rate. Reference rates come from a file you add to
data/rates/ (for example the RBI / FBIL reference rates, or your bank's card
rates): one row per date and currency, INR per one unit of the currency.

    Date,Currency,Rate
    05-11-2026,USD,88.4125

A rate is looked up for the date asked or the nearest earlier date within
MAX_GAP_DAYS (weekends and holidays have no reference rate). Past that, there
is no rate, and whatever needed it says so instead of guessing.

The demo writes a synthetic table (rates/reference.csv, marked synthetic) so
the FX views have something to show.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

MAX_GAP_DAYS = 7


@dataclass
class RefRates:
    series: dict[str, list[tuple[date, Decimal]]] = field(default_factory=dict)
    source: str = ""

    def add(self, cur: str, d: date, rate: Decimal) -> None:
        self.series.setdefault(cur, []).append((d, rate))

    def finish(self) -> "RefRates":
        for cur, rows in self.series.items():
            rows.sort()
            dedup: dict[date, Decimal] = {}
            for d, r in rows:
                dedup[d] = r                # the last row for a date wins
            self.series[cur] = sorted(dedup.items())
        return self

    def __bool__(self) -> bool:
        return bool(self.series)

    def on(self, cur: str, d: date) -> Optional[tuple[Decimal, date]]:
        """(rate, the date it is for) on d or the nearest earlier date within MAX_GAP_DAYS."""
        if cur == "INR":
            return Decimal("1"), d
        rows = self.series.get(cur)
        if not rows:
            return None
        k = bisect.bisect_right(rows, (d, Decimal("Infinity"))) - 1
        if k < 0 or (d - rows[k][0]).days > MAX_GAP_DAYS:
            return None
        return rows[k][1], rows[k][0]

    def rate(self, cur: str, d: date) -> Optional[Decimal]:
        hit = self.on(cur, d)
        return hit[0] if hit else None


def synthetic(mids: dict[str, Decimal], start: date, end: date) -> RefRates:
    """A smooth, deterministic reference table around the generator's mid rates (weekdays only)."""
    import math
    r = RefRates(source="synthetic")
    d = start
    while d <= end:
        if d.weekday() < 5:
            k = (d - start).days
            for cur, mid in mids.items():
                phase = sum(map(ord, cur)) % 17
                drift = Decimal(str(round(0.025 * math.sin((k + phase * 9) / 45.0), 6)))
                r.add(cur, d, (mid * (1 + drift)).quantize(Decimal("0.0001")))
        d += timedelta(days=1)
    return r.finish()
