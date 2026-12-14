"""Selectable period [start, end]: defaults, MSK bounds, validation, hints."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from tinvest.execution.period import (
    DEFAULT_WINDOW_DAYS,
    estimate_trading_days,
    parse_date,
    period_bounds,
    resolve_period,
    short_period_hint,
    validate_period,
)

TODAY = date(2025, 6, 15)


def test_defaults_are_today_and_rolling_window() -> None:
    start, end = resolve_period({}, today=TODAY)
    assert end == TODAY
    assert start == TODAY - timedelta(days=DEFAULT_WINDOW_DAYS)
    assert DEFAULT_WINDOW_DAYS == 730


def test_empty_strings_mean_defaults() -> None:
    start, end = resolve_period({"start_date": "", "end_date": None}, today=TODAY)
    assert (start, end) == (TODAY - timedelta(days=730), TODAY)


def test_explicit_iso_and_russian_dates() -> None:
    assert parse_date("2024-03-05") == date(2024, 3, 5)
    assert parse_date("05.03.2024") == date(2024, 3, 5)
    start, end = resolve_period({"start_date": "01.02.2024", "end_date": "10.02.2024"}, today=TODAY)
    assert (start, end) == (date(2024, 2, 1), date(2024, 2, 10))


def test_period_bounds_are_inclusive_moscow_days_in_utc() -> None:
    lo, hi = period_bounds(date(2024, 1, 1), date(2024, 1, 2))
    # 00:00 MSK (UTC+3) = previous day 21:00 UTC.
    assert lo == datetime(2023, 12, 31, 21, 0, tzinfo=timezone.utc)
    # End of 2024-01-02 MSK = 2024-01-02 20:59:59.999 UTC.
    assert hi == datetime(2024, 1, 2, 20, 59, 59, 999000, tzinfo=timezone.utc)
    assert hi - lo == timedelta(days=2) - timedelta(milliseconds=1)


@pytest.mark.parametrize(
    "sample",
    [
        {"start_date": "2024-02-10", "end_date": "2024-02-01"},
        {"end_date": "2025-06-16"},
        {"start_date": "1989-12-31", "end_date": "2024-01-01"},
        {"start_date": "garbage", "end_date": "2024-01-01"},
    ],
)
def test_invalid_period_raises_value_error(sample) -> None:
    with pytest.raises(ValueError):
        resolve_period(sample, today=TODAY)


def test_validate_period_accepts_equal_and_rejects_future() -> None:
    validate_period(date(2024, 1, 1), date(2024, 1, 1), today=TODAY)
    with pytest.raises(ValueError, match="будущем"):
        validate_period(date(2024, 1, 1), date(2025, 6, 16), today=TODAY)


def test_estimate_trading_days_counts_weekdays() -> None:
    # 2024-01-01 is Monday; 7 weekdays in Jan 1..7 plus weekend on 6,7.
    assert estimate_trading_days(date(2024, 1, 1), date(2024, 1, 7)) == 5
    assert estimate_trading_days(date(2024, 1, 7), date(2024, 1, 1)) == 0


def test_short_period_hint_deficit_to_weeks() -> None:
    # 247 bars: deficit 5 bars => one week.
    hint = short_period_hint(date(2024, 1, 1), date(2024, 12, 31), min_bars=252, available_bars=247)
    assert hint == "Не хватает 5 баров — увеличьте период минимум на 1 нед."
    assert short_period_hint(date(2024, 1, 1), date(2025, 12, 31), min_bars=252, available_bars=252) is None
    # Without actual bars it estimates weekdays.
    short = short_period_hint(date(2024, 1, 1), date(2024, 1, 10), min_bars=252)
    assert short is not None and "Не хватает" in short and "нед." in short
