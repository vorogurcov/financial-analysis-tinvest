"""Incremental ingest policy: initial / backfill / top-up / refresh / covered."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse.candles import CandleState
from tinvest.client.frames import CandleFrame
from tinvest.common.cancel import CancelToken, RunCancelled, cancel_scope
from tinvest.execution.period import period_bounds
from tinvest.market import ingest as ingest_module
from tinvest.market.ingest import MARKET_HISTORY_DAYS, ingest_ticker
from tinvest.research.universe import BETWEEN_INSTRUMENTS_S, RETRY_PAUSES_S

MAX_TIME = datetime(2024, 1, 10, tzinfo=timezone.utc)
START = date(2022, 1, 1)
END = date(2024, 1, 31)


def _frame(rows: int = 5) -> CandleFrame:
    return CandleFrame.build(
        pd.DataFrame(
            {
                "time": pd.date_range("2024-01-01", periods=rows, freq="D", tz="UTC"),
                "open": np.full(rows, 100.0),
                "high": np.full(rows, 101.0),
                "low": np.full(rows, 99.0),
                "close": np.full(rows, 100.5),
                "volume": np.full(rows, 10, dtype="int64"),
            }
        )
    )


class Harness:
    """Records the API calls, the writes and the pauses of one ingest."""

    def __init__(self) -> None:
        self.state_value = CandleState(0, None, None)
        self.outcomes: list[Any] = []
        self.fetches: list[dict[str, Any]] = []
        self.writes: list[dict[str, Any]] = []
        self.pauses: list[float] = []
        self.checks = 0
        self.cancel_on_check: int | None = None
        self.write_error: Exception | None = None

    def fetch(self, token: str, config: Any, *, allow_empty: bool, since: Any, until: Any = None) -> Any:
        self.fetches.append(
            {
                "ticker": config.ticker,
                "allow_empty": allow_empty,
                "since": since,
                "until": until,
            }
        )
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return _frame()

    def write(self, client: Any, ticker: str, frame: Any, **kwargs: Any) -> int:
        del client
        self.writes.append({"ticker": ticker, "frame": frame, **kwargs})
        if self.write_error is not None:
            raise self.write_error
        return len(frame)

    def state(self, client: Any, ticker: str, *, class_code: str) -> CandleState:
        del client, ticker, class_code
        return self.state_value

    def check_cancel(self) -> None:
        self.checks += 1
        if self.cancel_on_check is not None and self.checks >= self.cancel_on_check:
            raise RunCancelled("Отменено пользователем")


@pytest.fixture()
def harness(monkeypatch: pytest.MonkeyPatch) -> Harness:
    h = Harness()
    monkeypatch.setattr(ingest_module, "candle_state", h.state)
    monkeypatch.setattr(ingest_module, "fetch_candles", h.fetch)
    monkeypatch.setattr(ingest_module, "write_candles_daily", h.write)
    monkeypatch.setattr(ingest_module, "_sleep", h.pauses.append)
    monkeypatch.setattr(ingest_module, "check_cancel", h.check_cancel)
    return h


def _ingest(**kwargs: Any):
    parameters: dict[str, Any] = {
        "ticker": "AAA",
        "figi": "FIGI_AAA",
        "class_code": "TQBR",
        "refresh": False,
        "start": START,
        "end": END,
    }
    parameters.update(kwargs)
    return ingest_ticker("client", "token", **parameters)


def _assert_period_window(result) -> None:
    lo, hi = period_bounds(START, END)
    assert result.window_start == lo
    assert result.window_end == hi


def test_market_history_days_is_the_default_window_constant() -> None:
    assert MARKET_HISTORY_DAYS == 730


def test_initial_downloads_the_selected_window(harness: Harness) -> None:
    result = _ingest()

    assert result.mode == "initial"
    assert result.error is None
    assert result.n_fetched == 5
    assert result.n_total == 5
    _assert_period_window(result)
    assert harness.fetches[0]["allow_empty"] is False
    assert harness.fetches[0]["since"] == result.window_start
    assert harness.fetches[0]["until"] == result.window_end
    assert result.window_end > result.window_start
    assert harness.writes[0]["ticker"] == "AAA"
    assert harness.writes[0]["class_code"] == "TQBR"
    assert harness.writes[0]["figi"] == "FIGI_AAA"


def test_existing_history_tops_up_only_the_tail(harness: Harness) -> None:
    harness.state_value = CandleState(100, datetime(2020, 1, 1), MAX_TIME)

    result = _ingest()

    assert result.mode == "topup"
    assert result.window_start == MAX_TIME
    assert harness.fetches[0]["since"] == MAX_TIME
    assert harness.fetches[0]["until"] == result.window_end
    assert harness.fetches[0]["allow_empty"] is True
    # The overlapping last bar is re-fetched, so the count is approximate.
    assert result.n_total == 100


def test_missing_head_is_a_backfill_of_the_full_window(harness: Harness) -> None:
    # Stored history starts after the selected start: one full-window fetch
    # covers the missing head, and upsert is idempotent for the overlap.
    harness.state_value = CandleState(100, datetime(2023, 6, 1), MAX_TIME)

    result = _ingest()

    assert result.mode == "backfill"
    _assert_period_window(result)
    assert harness.fetches[0]["since"] == result.window_start
    assert harness.fetches[0]["until"] == result.window_end
    assert harness.fetches[0]["allow_empty"] is True


def test_strict_coverage_makes_no_api_call(harness: Harness) -> None:
    lo, hi = period_bounds(START, END)
    harness.state_value = CandleState(500, lo, hi)

    result = _ingest()

    assert result.mode == "covered"
    assert result.n_fetched == 0
    assert result.n_total == 500
    assert result.window_start is None and result.window_end is None
    assert harness.fetches == []
    assert harness.writes == []
    assert harness.pauses == []


def test_weekend_boundary_is_an_honest_cheap_backfill(harness: Harness) -> None:
    # Sunday start: stored bars only exist on trading days, so min_time > lo
    # remains true and the next run does a cheap allow_empty backfill.
    weekend_start = date(2024, 1, 7)  # Sunday
    lo, hi = period_bounds(weekend_start, END)
    harness.state_value = CandleState(100, datetime(2024, 1, 8, tzinfo=timezone.utc), hi)

    result = _ingest(start=weekend_start)

    assert result.mode == "backfill"
    assert result.window_start == lo
    assert result.window_end == hi
    assert harness.fetches[0]["since"] == lo
    assert harness.fetches[0]["allow_empty"] is True


def test_refresh_reloads_the_selected_window_without_narrowing(harness: Harness) -> None:
    harness.state_value = CandleState(100, datetime(2015, 1, 1), MAX_TIME)

    result = _ingest(refresh=True)

    assert result.mode == "refresh"
    _assert_period_window(result)
    assert harness.fetches[0]["allow_empty"] is False


def test_refresh_of_a_new_ticker_is_an_initial_download(harness: Harness) -> None:
    result = _ingest(refresh=True)
    assert result.mode == "initial"


def test_empty_top_up_is_not_an_error(harness: Harness) -> None:
    harness.state_value = CandleState(100, datetime(2020, 1, 1), MAX_TIME)
    harness.outcomes = [CandleFrame.blank()]

    result = _ingest()

    assert result.error is None
    assert result.n_fetched == 0
    assert result.n_total == 100
    assert harness.writes[0]["frame"].empty


def test_initial_failure_leaves_the_ticker_without_data(harness: Harness) -> None:
    harness.outcomes = [RuntimeError("api is down")] * (1 + len(RETRY_PAUSES_S))

    result = _ingest()

    assert result.mode == "initial"
    assert result.error == "api is down"
    assert result.n_total == 0
    assert result.n_fetched == 0
    assert harness.writes == []


def test_failed_top_up_keeps_the_accumulated_history(harness: Harness) -> None:
    harness.state_value = CandleState(100, datetime(2020, 1, 1), MAX_TIME)
    harness.outcomes = [RuntimeError("network blip")] * (1 + len(RETRY_PAUSES_S))

    result = _ingest()

    assert result.mode == "topup"
    assert result.error == "network blip"
    assert result.n_total == 100
    assert result.n_fetched == 0


def test_retries_then_succeeds(harness: Harness) -> None:
    harness.outcomes = [RuntimeError("temporary"), RuntimeError("temporary"), _frame()]

    result = _ingest()

    assert result.error is None
    assert len(harness.fetches) == 3
    assert harness.pauses[:2] == list(RETRY_PAUSES_S[:2])
    assert harness.pauses[-1] == BETWEEN_INSTRUMENTS_S


def test_exhausted_retries_report_the_last_error(harness: Harness) -> None:
    harness.outcomes = [RuntimeError("still down")] * (1 + len(RETRY_PAUSES_S))

    result = _ingest()

    assert result.error == "still down"
    assert len(harness.fetches) == 1 + len(RETRY_PAUSES_S)
    assert harness.pauses[:-1] == list(RETRY_PAUSES_S)
    assert harness.pauses[-1] == BETWEEN_INSTRUMENTS_S


def test_one_pause_per_instrument_including_an_empty_top_up(harness: Harness) -> None:
    harness.state_value = CandleState(100, datetime(2020, 1, 1), MAX_TIME)
    harness.outcomes = [CandleFrame.blank()]

    _ingest()

    assert harness.pauses == [BETWEEN_INSTRUMENTS_S]


def test_a_write_failure_is_reported_not_raised(harness: Harness) -> None:
    harness.write_error = ValueError("non-finite close")

    result = _ingest()

    assert result.error == "non-finite close"
    assert result.n_total == 0


def test_cancellation_is_not_swallowed(harness: Harness) -> None:
    harness.outcomes = [RunCancelled("Отменено пользователем")]

    with pytest.raises(RunCancelled):
        _ingest()
    assert harness.pauses == []


def test_a_cancelled_run_stops_between_attempts(harness: Harness) -> None:
    # The first attempt fails, then the retry checkpoint sees the cancellation.
    harness.outcomes = [RuntimeError("first attempt fails"), _frame()]
    harness.cancel_on_check = 2

    with cancel_scope(CancelToken()):
        with pytest.raises(RunCancelled):
            _ingest()

    assert len(harness.fetches) == 1
    assert harness.writes == []
