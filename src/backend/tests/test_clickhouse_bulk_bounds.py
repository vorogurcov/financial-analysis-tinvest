"""Bulk candle read accepts inclusive bounds and keeps the unbounded SQL intact."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd

from tinvest.clickhouse.candles import CANDLE_COLUMNS, read_candles_bulk


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def query_df(self, sql: str, parameters: dict[str, Any] | None = None) -> pd.DataFrame:
        self.calls.append((sql, dict(parameters or {})))
        return pd.DataFrame(columns=["ticker", *CANDLE_COLUMNS])


def test_bulk_with_bounds_adds_parameters_and_conditions() -> None:
    client = FakeClient()
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 2, 1, 12, 30, tzinfo=timezone.utc)
    read_candles_bulk(client, ["AAA", "BBB"], start=start, end=end)
    sql, parameters = client.calls[-1]
    assert "time >= {start:DateTime64(3)}" in sql
    assert "time <= {end:DateTime64(3)}" in sql
    assert "ORDER BY ticker, time" in sql
    assert parameters == {
        "tickers": ["AAA", "BBB"],
        "class_code": "TQBR",
        "start": start,
        "end": end,
    }


def test_bulk_without_bounds_has_no_time_conditions() -> None:
    client = FakeClient()
    read_candles_bulk(client, ["AAA"])
    sql, parameters = client.calls[-1]
    assert "time >=" not in sql
    assert "time <=" not in sql
    assert parameters == {"tickers": ["AAA"], "class_code": "TQBR"}
