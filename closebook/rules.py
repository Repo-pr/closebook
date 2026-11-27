"""FEMA realisation clock for export of services.

The regulations were read on the Reserve Bank's
consolidated pages on 5 November 2026, not in the Official Gazette, so two
commencement dates are the notification dates, ASSUMED. An invoice dated
within 30 days of such a change is marked unsettled rather than decided.

Not tax or legal advice: an Authorised Dealer may extend the period on the
exporter's request (regulation 5(1), second proviso). Confirm with your AD bank.
"""

from __future__ import annotations

import calendar
from datetime import date
from typing import NamedTuple

READ_ON = date(2026, 11, 5)
SOURCES = (
    ("the 2026 regulations, amended up to 2 November 2026",
     "https://www.rbi.org.in/Scripts/BS_FemaNotifications.aspx?Id=13277"),
    ("the September 2026 amendment, which put nine months where fifteen stood",
     "https://www.rbi.org.in/Scripts/BS_FemaNotifications.aspx?Id=13714"),
    ("the 2015 regulations, amended up to 5 June 2026",
     "https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=10256&Mode=0"),
    ("the November 2025 amendment, which opened the 15-month window",
     "https://www.rbi.org.in/Scripts/BS_FemaNotifications.aspx?Id=12923"),
    ("the June 2026 amendment, which closed it",
     "https://www.rbi.org.in/Scripts/BS_FemaNotifications.aspx?Id=13467"),
)


class Rule(NamedTuple):
    start: date             # first invoice date it governs
    months: int
    runs_from: str
    regulation: str
    start_unverified: bool  # notification date assumed to be commencement


REALISATION = (
    Rule(date.min, 9, "the date of export", "regulation 9(1), FEMA 23(R)/2015-RB", False),
    Rule(date(2025, 11, 13), 15, "the date of export",
         "regulation 9(1), FEMA 23(R)/2015-RB, as amended by FEMA 23(R)/(7)/2025-RB "
         "dated 13 November 2025", True),
    Rule(date(2026, 6, 5), 9, "the date of export",
         "regulation 9(1), FEMA 23(R)/2015-RB, as amended by FEMA 23(R)/(8)/2026-RB "
         "dated 5 June 2026", True),
    Rule(date(2026, 10, 1), 9, "the date of invoice, for services",
         "regulation 5(1)(a), FEMA 23(R)/2026-RB, as amended by FEMA 23(R)/(1)/2026-RB "
         "dated 22 September 2026", False),
)
REGS_2026_FROM = date(2026, 10, 1)
INR_MONTHS = 12            # invoiced/settled in INR, regulation 5(1) first proviso
PAST_DUE_BAR_MONTHS = 12   # regulation 13: a year past due -> advance-only exports
UNSETTLED_DAYS = 30


def add_months(d: date, months: int) -> date:
    """`months` after `d`, on the last day of the month where the day is gone."""
    index = d.month - 1 + months
    year, month = d.year + index // 12, index % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def rule_for(issue_date: date) -> Rule:
    return [r for r in REALISATION if r.start <= issue_date][-1]


class Due(NamedTuple):
    due: date
    rule: Rule
    months: int
    unsettled: bool        # near a change whose commencement is assumed

    def cite(self) -> str:
        s = f"{self.months} months from {self.rule.runs_from}, {self.rule.regulation}"
        if self.unsettled:
            s += "; dated near a change whose commencement is assumed: confirm with your AD bank"
        return s


def realisation_due(issue_date: date, currency: str = "USD") -> Due:
    rule = rule_for(issue_date)
    months = INR_MONTHS if currency == "INR" and rule.start >= REGS_2026_FROM else rule.months
    unsettled = any(r.start_unverified and abs((issue_date - r.start).days) <= UNSETTLED_DAYS
                    for r in REALISATION)
    return Due(add_months(issue_date, months), rule, months, unsettled)


def past_due_bar(due: date, as_of: date) -> bool:
    return add_months(due, PAST_DUE_BAR_MONTHS) < as_of
