"""Incremental collection of daily candles into ClickHouse.

The collection window is the selected research period ``[start, end]``: its
inclusive Moscow-day bounds become ``lo, hi = period_bounds(start, end)``. The
default period is ``end - 730 days`` (see :mod:`tinvest.execution.period`), and
``MARKET_HISTORY_DAYS`` stays as the public name of that default window.

Policy for one ticker, by the state of ``candles_daily``:

=============  =========  ==========  ==========================  ==============
stored rows     refresh    mode        API window                  allow_empty
=============  =========  ==========  ==========================  ==============
none            any        initial     ``[lo, hi]``                no
some            true       refresh     ``[lo, hi]``                no
some            false      backfill    ``[lo, hi]``                yes
some            false      topup       ``[max_time, hi]``          yes
some            false      covered     no API call                 —
=============  =========  ==========  ==========================  ==============

``covered`` is only reached when the stored range strictly covers ``[lo, hi]``
(``min_time <= lo`` and ``max_time >= hi``). Candles exist only on trading
days, so a weekend/holiday boundary makes ``min_time > lo`` or ``max_time < hi``
remain true and the next run pays a cheap empty ``backfill``/``topup`` with
``allow_empty=True``. That is honest and acceptable; no separate coverage table
is invented.

The top-up starts at ``max_time``, not after it: the last bar of a previous
sweep may have been unfinished, and the upsert replaces it with the final
version. Today's unfinished bar is stored raw and dropped by ``clean_ohlcv``
when the panel is assembled, exactly like the file-based world.

Stored history is never deleted or narrowed: ``refresh`` only re-fetches the
selected window and upserts it; rows outside the window stay untouched.

A failed top-up/backfill is not fatal when history exists ("degraded" mode):
the ticker stays in the panel on what it already has and the failure goes to
the journal. Only a ticker with no rows at all is excluded with ``fetch_error``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import time
from typing import Any, Final

from tinvest.clickhouse.candles import CandleState, candle_state, write_candles_daily
from tinvest.client import CandleFrame, FetchConfig, fetch_candles
from tinvest.common.cancel import RunCancelled, check_cancel
from tinvest.execution.period import DEFAULT_WINDOW_DAYS, period_bounds
from tinvest.research.universe import BETWEEN_INSTRUMENTS_S, RETRY_PAUSES_S

#: Default download window: two years. Public legacy name of ``DEFAULT_WINDOW_DAYS``.
MARKET_HISTORY_DAYS: Final = DEFAULT_WINDOW_DAYS

MODE_INITIAL: Final = "initial"
MODE_TOPUP: Final = "topup"
MODE_BACKFILL: Final = "backfill"
MODE_REFRESH: Final = "refresh"
MODE_COVERED: Final = "covered"

#: Indirection so tests can record pauses without patching the ``time`` module.
_sleep = time.sleep


@dataclass(frozen=True)
class IngestResult:
    """Outcome of one ticker. ``error`` set means "see the policy above"."""

    ticker: str
    mode: str
    n_fetched: int
    n_total: int
    window_start: datetime | None
    window_end: datetime | None
    error: str | None


def ingest_ticker(
    client: Any,
    token: str,
    *,
    ticker: str,
    figi: str,
    class_code: str,
    refresh: bool,
    start: date,
    end: date,
) -> IngestResult:
    """Bring one ticker up to date; never raises except ``RunCancelled``."""
    state = candle_state(client, ticker, class_code=class_code)
    lo, hi = period_bounds(start, end)
    mode, window_start, window_end = _plan(state, refresh=refresh, start=start, end=end)
    if mode == MODE_COVERED:
        return IngestResult(
            ticker=str(ticker),
            mode=mode,
            n_fetched=0,
            n_total=state.n_rows,
            window_start=None,
            window_end=None,
            error=None,
        )
    allow_empty = mode in {MODE_TOPUP, MODE_BACKFILL}

    try:
        frame = _fetch_with_retries(
            token,
            ticker=ticker,
            figi=figi,
            class_code=class_code,
            since=window_start,
            until=window_end if window_end is not None else hi,
            allow_empty=allow_empty,
        )
    except RunCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 — one ticker must not stop the sweep
        _sleep(BETWEEN_INSTRUMENTS_S)
        return _failed(ticker, state, mode, window_start, window_end, exc)

    # Rate limit as in the legacy sweep: one pause per instrument, after the
    # (possibly empty) API call.
    _sleep(BETWEEN_INSTRUMENTS_S)

    try:
        written = write_candles_daily(
            client,
            ticker,
            frame,
            class_code=class_code,
            figi=figi,
        )
    except RunCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 — a bad row is an error, not a crash
        return _failed(ticker, state, mode, window_start, window_end, exc)

    return IngestResult(
        ticker=str(ticker),
        mode=mode,
        n_fetched=int(written),
        # Approximation good enough for the degraded policy: whether the ticker
        # has data at all. The exact count comes from the SQL read.
        n_total=max(state.n_rows, int(written)),
        window_start=window_start,
        window_end=window_end,
        error=None,
    )


def _plan(
    state: CandleState,
    *,
    refresh: bool,
    start: date,
    end: date,
) -> tuple[str, datetime | None, datetime | None]:
    """Decide the mode and the API window from the stored state."""
    lo, hi = period_bounds(start, end)
    if state.n_rows == 0 or state.min_time is None or state.max_time is None:
        return MODE_INITIAL, lo, hi
    min_time = _utc(state.min_time)
    max_time = _utc(state.max_time)
    if refresh:
        return MODE_REFRESH, lo, hi
    if min_time > lo:
        # One fetch of the full window covers both the missing head and tail;
        # the upsert is idempotent for the already stored overlap.
        return MODE_BACKFILL, lo, hi
    if max_time < hi:
        return MODE_TOPUP, max_time, hi
    return MODE_COVERED, None, None


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _fetch_with_retries(
    token: str,
    *,
    ticker: str,
    figi: str,
    class_code: str,
    since: datetime | None,
    until: datetime | None,
    allow_empty: bool,
) -> CandleFrame:
    last_error: Exception | None = None
    attempts = 1 + len(RETRY_PAUSES_S)
    for attempt in range(attempts):
        check_cancel()
        try:
            return fetch_candles(
                token,
                FetchConfig(ticker=ticker, class_code=class_code, figi=figi or None),
                allow_empty=allow_empty,
                since=since,
                until=until,
            )
        except RunCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 — retried, then reported
            last_error = exc
            if attempt < len(RETRY_PAUSES_S):
                _sleep(RETRY_PAUSES_S[attempt])
    assert last_error is not None
    raise last_error


def _failed(
    ticker: str,
    state: CandleState,
    mode: str,
    window_start: datetime | None,
    window_end: datetime | None,
    exc: Exception,
) -> IngestResult:
    return IngestResult(
        ticker=str(ticker),
        mode=mode,
        n_fetched=0,
        n_total=state.n_rows,
        window_start=window_start,
        window_end=window_end,
        error=str(exc) or exc.__class__.__name__,
    )


__all__ = [
    "MARKET_HISTORY_DAYS",
    "MODE_BACKFILL",
    "MODE_COVERED",
    "MODE_INITIAL",
    "MODE_REFRESH",
    "MODE_TOPUP",
    "IngestResult",
    "ingest_ticker",
]
