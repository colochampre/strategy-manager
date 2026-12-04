"""Billing periods and plan dates (paid-plans D12, D15, D20).

A plan date is the last second of its day in UTC, so a plan "until Dec 14" runs through
the 14th. A period adds one or twelve calendar months, the day clamped to the target
month's last (Jan 31 plus a month is Feb 28, or 29 in a leap year). It mirrors
``frontend/src/features/users/plan.ts``, the way the admin's "+1 month" counts.
"""

import calendar
from datetime import UTC, datetime, time
from enum import StrEnum


class Period(StrEnum):
    MONTH = "MONTH"
    YEAR = "YEAR"

    @property
    def months(self) -> int:
        return 1 if self is Period.MONTH else 12


_END_OF_DAY = time(23, 59, 59, tzinfo=UTC)


def end_of_day(instant: datetime) -> datetime:
    """The last second (23:59:59, UTC) of the UTC day ``instant`` falls on."""
    return datetime.combine(instant.astimezone(UTC).date(), _END_OF_DAY)


def add_months(instant: datetime, months: int) -> datetime:
    """The UTC day of ``instant`` plus ``months`` calendar months, the day clamped to the
    target month's last, as the last second of that day."""
    day = instant.astimezone(UTC).date()
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    return datetime.combine(
        day.replace(year=year, month=month, day=min(day.day, last)), _END_OF_DAY
    )
