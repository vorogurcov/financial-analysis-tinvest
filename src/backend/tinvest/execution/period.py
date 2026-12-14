"""User-selectable research period ``[start, end]``.

Pure date logic: no I/O, no ClickHouse and no API calls. The default window is
``end - 730 calendar days`` (about 500 trading bars), which is comfortably above
the default ``min_bars=252`` and is what the volatility forecast gate expects
for ``min_market_days=400``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time, timedelta, timezone
from math import ceil
from typing import Any, Final
from zoneinfo import ZoneInfo

#: Default length of the rolling window in calendar days.
DEFAULT_WINDOW_DAYS: Final = 730

#: Earliest supported period start.
MIN_START_DATE: Final = date(1990, 1, 1)

#: Recommended minimum number of trading bars for reliable experiments.
RECOMMENDED_MIN_BARS: Final = 252

_MOSCOW = ZoneInfo("Europe/Moscow")


def moscow_today() -> date:
    """Today in Moscow; kept local so this pure module has no package imports."""
    return datetime.now(_MOSCOW).date()


def parse_date(raw: str | date | datetime) -> date:
    """Parse an ISO ``YYYY-MM-DD`` or Russian ``DD.MM.YYYY`` date."""
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str):
        raise ValueError(f"Некорректная дата: {raw!r}. Ожидается ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.")
    text = raw.strip()
    if not text:
        raise ValueError("Дата не задана. Ожидается ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.")
    for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise ValueError(f"Некорректная дата: {raw!r}. Ожидается ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.")


def validate_period(start: date, end: date, *, today: date | None = None) -> None:
    """Validate an explicit period; raises ``ValueError`` with a Russian text."""
    current = today if today is not None else moscow_today()
    if start > end:
        raise ValueError(
            f"Начало периода ({start.isoformat()}) должно быть не позже конца "
            f"({end.isoformat()})."
        )
    if end > current:
        raise ValueError(
            f"Конец периода ({end.isoformat()}) не может быть в будущем "
            f"(сегодня {current.isoformat()})."
        )
    if start < MIN_START_DATE:
        raise ValueError(
            f"Начало периода ({start.isoformat()}) раньше поддерживаемой даты "
            f"{MIN_START_DATE.isoformat()}."
        )


def _sample_value(sample: Mapping[str, Any], key: str) -> Any:
    value: Any = sample.get(key) if isinstance(sample, Mapping) else None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (date, datetime)):
        return value
    return None


def resolve_period(
    sample: Mapping[str, Any],
    *,
    today: date | None = None,
) -> tuple[date, date]:
    """Resolve defaults and validate the sample period.

    An empty ``end_date`` means today in Moscow; an empty ``start_date`` means
    ``end - DEFAULT_WINDOW_DAYS`` calendar days. The returned dates are concrete
    and are persisted back into ``run.sample`` by the service.
    """
    current = today if today is not None else moscow_today()
    raw_end = _sample_value(sample, "end_date")
    end = parse_date(raw_end) if raw_end is not None else current
    raw_start = _sample_value(sample, "start_date")
    start = parse_date(raw_start) if raw_start is not None else end - timedelta(days=DEFAULT_WINDOW_DAYS)
    validate_period(start, end, today=current)
    return start, end


def period_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """Inclusive MSK-day boundaries in UTC: ``[start 00:00, end 23:59:59.999]``."""
    lo_local = datetime.combine(start, time.min, tzinfo=_MOSCOW)
    hi_local = datetime.combine(end + timedelta(days=1), time.min, tzinfo=_MOSCOW) - timedelta(
        milliseconds=1
    )
    return lo_local.astimezone(timezone.utc), hi_local.astimezone(timezone.utc)


def estimate_trading_days(start: date, end: date) -> int:
    """Upper-bound count of trading days (weekdays) in the inclusive period."""
    if end < start:
        return 0
    count = 0
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            count += 1
        cursor += timedelta(days=1)
    return count


def short_period_hint(
    start: date,
    end: date,
    *,
    min_bars: int,
    available_bars: int | None = None,
) -> str | None:
    """Warning/hint when the period is shorter than the recommended minimum.

    ``available_bars`` is the actual number of trading bars in the panel; when
    omitted, weekdays in ``[start, end]`` are used as an upper estimate (five
    trading bars are treated as one week).
    """
    bars = int(available_bars) if available_bars is not None else estimate_trading_days(start, end)
    bars = max(0, bars)
    target = max(RECOMMENDED_MIN_BARS, int(min_bars))
    if bars >= target:
        return None
    deficit = target - bars
    weeks = max(1, ceil(deficit / 5))
    return f"Не хватает {deficit} баров — увеличьте период минимум на {weeks} нед."


__all__ = [
    "DEFAULT_WINDOW_DAYS",
    "MIN_START_DATE",
    "RECOMMENDED_MIN_BARS",
    "estimate_trading_days",
    "parse_date",
    "period_bounds",
    "resolve_period",
    "short_period_hint",
    "validate_period",
]
