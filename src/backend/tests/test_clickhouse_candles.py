"""SQL layer of layer-1 candles: normalization, SQL shape and bulk reads."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse import candles
from tinvest.clickhouse.candles import (
    DEFAULT_CLASS_CODE,
    CandleState,
    candle_state,
    count_candles,
    read_candles_bulk,
    read_candles_daily,
    write_candles_daily,
)
from tinvest.clickhouse.errors import ClickHouseStoreError
from tinvest.client.frames import CandleFrame


class FakeClient:
    def __init__(
        self,
        *,
        frame: pd.DataFrame | None = None,
        state: tuple[int, Any, Any] = (0, None, None),
    ) -> None:
        self.frame = frame
        self.state = state
        self.calls: list[tuple[str, str, Any]] = []

    def insert_df(self, table: str, frame: pd.DataFrame) -> None:
        self.calls.append(("insert_df", table, frame))

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> Any:
        self.calls.append(("query", sql, parameters))
        return SimpleNamespace(result_rows=[self.state])

    def query_df(self, sql: str, parameters: dict[str, Any] | None = None) -> pd.DataFrame:
        self.calls.append(("query_df", sql, parameters))
        assert self.frame is not None
        return self.frame.copy()


def _frame(rows: int = 3, *, ticker: str | None = None) -> CandleFrame:
    times = pd.date_range("2024-01-01", periods=rows, freq="D", tz="UTC")
    data = {
        "time": times,
        "open": np.linspace(100.0, 102.0, rows),
        "high": np.linspace(101.0, 103.0, rows),
        "low": np.linspace(99.0, 101.0, rows),
        "close": np.linspace(100.5, 102.5, rows),
        "volume": np.arange(rows, dtype="int64") + 10,
    }
    if ticker is not None:
        data["ticker"] = [ticker] * rows
    return CandleFrame.build(pd.DataFrame(data))


def test_write_normalizes_and_passes_provenance() -> None:
    client = FakeClient()

    written = write_candles_daily(client, "SBER", _frame(), figi="FIGI_SBER")

    assert written == 3
    kind, table, frame = client.calls[-1]
    assert (kind, table) == ("insert_df", "candles_daily")
    assert list(frame.columns) == [
        "ticker",
        "class_code",
        "figi",
        "time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "source",
    ]
    assert set(frame["ticker"]) == {"SBER"}
    assert set(frame["class_code"]) == {DEFAULT_CLASS_CODE}
    assert set(frame["source"]) == {"api"}
    assert frame["volume"].dtype == "int64"
    assert frame["open"].dtype == "float64"
    # Without an explicit fetched_at the ClickHouse DEFAULT now64(3) fires.
    assert "fetched_at" not in frame.columns


def test_write_accepts_explicit_provenance_and_fetched_at() -> None:
    client = FakeClient()

    write_candles_daily(
        client,
        "SBER",
        _frame(),
        class_code="TQTF",
        source="backfill",
        fetched_at=datetime(2020, 1, 1),
    )

    _, _, frame = client.calls[-1]
    assert set(frame["class_code"]) == {"TQTF"}
    assert set(frame["source"]) == {"backfill"}
    assert frame["fetched_at"].iloc[0] == pd.Timestamp("2020-01-01", tz="UTC")


def test_write_empty_frame_does_not_touch_the_driver() -> None:
    client = FakeClient()
    assert write_candles_daily(client, "SBER", CandleFrame.blank()) == 0
    assert client.calls == []


@pytest.mark.parametrize("column", ["close", "volume"])
def test_write_rejects_non_finite_values(column: str) -> None:
    client = FakeClient()
    frame = pd.DataFrame(_frame())
    frame.loc[1, column] = np.nan

    # A raw frame: ``CandleFrame.build`` already forbids a float volume, so the
    # writer's own guard is what is being checked here.
    with pytest.raises(ClickHouseStoreError, match=column):
        write_candles_daily(client, "SBER", frame)
    assert client.calls == []


def test_write_rejects_a_missing_time() -> None:
    client = FakeClient()
    frame = pd.DataFrame(_frame())
    frame.loc[0, "time"] = pd.NaT

    with pytest.raises(ClickHouseStoreError, match="missing time"):
        write_candles_daily(client, "SBER", CandleFrame.build(frame))


def test_read_uses_parameters_final_and_class_code() -> None:
    client = FakeClient(frame=pd.DataFrame(_frame()))
    start = datetime(2024, 1, 1)
    end = datetime(2024, 1, 3, tzinfo=timezone.utc)

    frame = read_candles_daily(client, "SBER", start=start, end=end)

    assert isinstance(frame, CandleFrame)
    assert len(frame) == 3
    assert frame["volume"].dtype == "int64"
    assert str(frame["time"].dtype).endswith("UTC]")
    sql, parameters = client.calls[-1][1], client.calls[-1][2]
    assert "FROM candles_daily FINAL" in sql
    assert "ticker = {ticker:String}" in sql
    assert "class_code = {class_code:String}" in sql
    assert "time >= {start:DateTime64(3)}" in sql
    assert "time <= {end:DateTime64(3)}" in sql
    assert "ORDER BY time" in sql
    assert parameters == {
        "ticker": "SBER",
        "class_code": "TQBR",
        "start": start.replace(tzinfo=timezone.utc),
        "end": end,
    }


def test_read_without_bounds_reads_the_whole_history() -> None:
    client = FakeClient(frame=pd.DataFrame(_frame()))
    read_candles_daily(client, "SBER", class_code="TQTF")
    sql, parameters = client.calls[-1][1], client.calls[-1][2]
    assert "time >=" not in sql
    assert parameters["class_code"] == "TQTF"


def test_read_missing_history_is_blank_not_an_error() -> None:
    client = FakeClient(frame=pd.DataFrame(columns=list(candles.CANDLE_COLUMNS)))
    frame = read_candles_daily(client, "SBER")
    assert isinstance(frame, CandleFrame)
    assert frame.empty


def test_bulk_reads_one_query_and_groups_by_ticker() -> None:
    rows = pd.concat(
        [
            pd.DataFrame(_frame()).assign(ticker="AAA"),
            pd.DataFrame(_frame()).assign(ticker="BBB"),
        ],
        ignore_index=True,
    )
    client = FakeClient(frame=rows)

    frames = read_candles_bulk(client, ["AAA", "BBB"])

    assert set(frames) == {"AAA", "BBB"}
    assert len(frames["AAA"]) == 3
    assert len(client.calls) == 1
    sql, parameters = client.calls[0][1], client.calls[0][2]
    assert "FROM candles_daily FINAL" in sql
    assert "ticker IN {tickers:Array(String)}" in sql
    assert "ORDER BY ticker, time" in sql
    assert parameters == {"tickers": ["AAA", "BBB"], "class_code": "TQBR"}


def test_bulk_empty_list_does_not_query() -> None:
    client = FakeClient()
    assert read_candles_bulk(client, []) == {}
    assert client.calls == []


def test_bulk_missing_rows_are_absent_from_the_map() -> None:
    client = FakeClient(frame=pd.DataFrame(columns=["ticker", *candles.CANDLE_COLUMNS]))
    assert read_candles_bulk(client, ["AAA"]) == {}


def test_candle_state_reads_count_and_bounds() -> None:
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 1, tzinfo=timezone.utc)
    client = FakeClient(state=(10, start.replace(tzinfo=None), end.replace(tzinfo=None)))

    state = candle_state(client, "SBER")

    assert state == CandleState(n_rows=10, min_time=start, max_time=end)
    sql, parameters = client.calls[-1][1], client.calls[-1][2]
    assert "count(), min(time), max(time)" in sql
    assert "FROM candles_daily FINAL" in sql
    assert parameters == {"ticker": "SBER", "class_code": "TQBR"}


def test_candle_state_of_an_absent_ticker() -> None:
    client = FakeClient(state=(0, None, None))
    assert candle_state(client, "SBER") == CandleState(0, None, None)


def test_count_candles_by_ticker_and_globally() -> None:
    client = FakeClient(state=(7, None, None))
    assert count_candles(client, ticker="SBER") == 7
    assert count_candles(client) == 7
    assert "ticker = {ticker:String}" in client.calls[0][1]
    assert "ticker = {ticker:String}" not in client.calls[1][1]
