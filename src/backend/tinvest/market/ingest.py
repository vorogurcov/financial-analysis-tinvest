"""Incremental collection of daily candles into ClickHouse.

The collection window is a constant, not a user parameter. ``MARKET_HISTORY_DAYS
= 730`` is the *minimum* amount of history downloaded for a ticker that has no
rows yet (and the window of an explicit ``refresh``); an existing ticker only
tops up the tail. Stored history is never deleted or narrowed: the panel and
every evaluation read everything ``candles_daily`` holds.

Policy for one ticker, by the state of ``candles_daily``:

==============  =========  =========  =========================  =============
stored rows     refresh    mode       API window                 allow_empty
==============  =========  =========  =========================  =============
none            any        initial    ``[now - 730d, now]``      no
some            false      topup      ``[max_time, now]``        yes
some            true       refresh    ``[now - 730d, now]``      no
==============  =========  =========  =========================  =============

The top-up starts at ``max_time``, not after it: the last bar of a previous
sweep may have been unfinished, and the upsert replaces it with the final
version. Today's unfinished bar is stored raw and dropped by ``clean_ohlcv``
when the panel is assembled, exactly like the file-based world.

A failed top-up is not fatal when history exists ("degraded" mode): the ticker
stays in the panel on what it already has and the failure goes to the journal.
Only a ticker with no rows at all is excluded with ``fetch_error``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import time
from typing import Any, Final

from tinvest.clickhouse.candles import CandleState, candle_state, write_candles_daily
from tinvest.client import CandleFrame, FetchConfig, fetch_candles
from tinvest.common.cancel import RunCancelled, check_cancel
from tinvest.research.universe import BETWEEN_INSTRUMENTS_S, RETRY_PAUSES_S

#: Minimum history downloaded for a ticker with no stored rows: two years.
#: Public holidays make ~500 trading bars out of 730 calendar days, comfortably
#: above the default ``min_bars=252``.
MARKET_HISTORY_DAYS: Final = 730

MODE_INITIAL: Final = "initial"
MODE_TOPUP: Final = "topup"
MODE_REFRESH: Final = "refresh"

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
) -> IngestResult:
    """Bring one ticker up to date; never raises except ``RunCancelled``."""
    state = candle_state(client, ticker, class_code=class_code)
    mode, window_start, window_end = _plan(state, refresh=refresh)
    allow_empty = mode == MODE_TOPUP

    try:
        frame = _fetch_with_retries(
            token,
            ticker=ticker,
            figi=figi,
            class_code=class_code,
            since=window_start,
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
    state: CandleState, *, refresh: bool
) -> tuple[str, datetime | None, datetime]:
    """Decide the mode and the API window from the stored state."""
    window_end = datetime.now(timezone.utc)
    full_window = window_end - timedelta(days=MARKET_HISTORY_DAYS)
    if state.n_rows == 0 or state.max_time is None:
        return MODE_INITIAL, full_window, window_end
    if refresh:
        return MODE_REFRESH, full_window, window_end
    return MODE_TOPUP, state.max_time, window_end


def _fetch_with_retries(
    token: str,
    *,
    ticker: str,
    figi: str,
    class_code: str,
    since: datetime | None,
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
    window_end: datetime,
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
    "MODE_INITIAL",
    "MODE_REFRESH",
    "MODE_TOPUP",
    "IngestResult",
    "ingest_ticker",
]
