"""Plan dates and calendar months (paid-plans D15, D20): a date is the last second of its
day in UTC, and months clamp to the target month's last day."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from strategy_manager.billing.domain.period import Period, add_months, end_of_day


def _at(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


def test_a_month_is_one_calendar_month_and_a_year_twelve() -> None:
    assert Period.MONTH.months == 1
    assert Period.YEAR.months == 12


def test_end_of_day_is_the_last_second_of_the_utc_day() -> None:
    assert end_of_day(_at(2026, 12, 4, 0, 0, 0)) == _at(2026, 12, 4, 23, 59, 59)
    assert end_of_day(_at(2026, 12, 4, 23, 59, 59)) == _at(2026, 12, 4, 23, 59, 59)


def test_end_of_day_reads_the_utc_day_not_the_local_one() -> None:
    argentina = timezone(timedelta(hours=-3))
    late_evening_in_argentina = datetime(2026, 12, 4, 22, 0, tzinfo=argentina)  # 01:00Z on the 5th

    assert end_of_day(late_evening_in_argentina) == _at(2026, 12, 5, 23, 59, 59)


def test_a_month_added_to_the_end_of_a_day_lands_on_the_same_day_of_the_next_month() -> None:
    assert add_months(_at(2026, 12, 14, 23, 59, 59), 1) == _at(2027, 1, 14, 23, 59, 59)


def test_a_day_past_the_end_of_the_target_month_clamps_to_its_last_day() -> None:
    assert add_months(_at(2026, 1, 31, 23, 59, 59), 1) == _at(2026, 2, 28, 23, 59, 59)
    assert add_months(_at(2026, 3, 31, 23, 59, 59), 1) == _at(2026, 4, 30, 23, 59, 59)


def test_a_leap_year_february_has_a_twenty_ninth() -> None:
    assert add_months(_at(2028, 1, 31, 23, 59, 59), 1) == _at(2028, 2, 29, 23, 59, 59)
    assert add_months(_at(2028, 2, 29, 23, 59, 59), 12) == _at(2029, 2, 28, 23, 59, 59)


def test_twelve_months_cross_the_year() -> None:
    assert add_months(_at(2026, 12, 4, 10, 0, 0), 12) == _at(2027, 12, 4, 23, 59, 59)
    assert add_months(_at(2026, 11, 30, 23, 59, 59), 3) == _at(2027, 2, 28, 23, 59, 59)


@pytest.mark.parametrize("hour", [0, 12, 23])
def test_the_hour_of_the_instant_does_not_move_the_day(hour: int) -> None:
    assert add_months(_at(2026, 6, 10, hour), 1) == _at(2026, 7, 10, 23, 59, 59)
