"""journals: dropped returns round trip and idempotent key."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd

from tinvest.clickhouse.journals import (
    DROPPED_COLUMNS,
    read_dropped_returns,
    write_dropped_returns,
)


class FakeClient:
    def __init__(self, frame: pd.DataFrame | None = None) -> None:
        self.frame = frame
        self.calls: list[tuple[str, str, Any]] = []

    def insert_df(self, table: str, frame: pd.DataFrame) -> None:
        self.calls.append(("insert_df", table, frame))

    def query_df(self, sql: str, parameters: dict[str, Any] | None = None) -> pd.DataFrame:
        self.calls.append(("query_df", sql, parameters))
        assert self.frame is not None
        return self.frame.copy()


def _dropped() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ["AAA"],
            "time": pd.to_datetime(["2024-01-02"], utc=True),
            "close_prev": [100.0],
            "close": [200.0],
            "simple_return": [1.0],
            "reason": ["abs_simple_return_gt_0.5"],
        }
    )


def test_write_adds_the_sample_id_and_returns_the_row_count() -> None:
    client = FakeClient()

    written = write_dropped_returns(client, "sha256:s", _dropped())

    assert written == 1
    kind, table, frame = client.calls[-1]
    assert (kind, table) == ("insert_df", "dropped_returns")
    assert list(frame.columns) == ["sample_id", *DROPPED_COLUMNS]
    assert set(frame["sample_id"]) == {"sha256:s"}
    assert frame["time"].dt.tz is not None
    assert frame["simple_return"].dtype == "float64"


def test_write_empty_journal_does_not_touch_the_driver() -> None:
    client = FakeClient()
    assert write_dropped_returns(client, "sha256:s", pd.DataFrame()) == 0
    assert client.calls == []


def test_write_rejects_a_frame_without_the_documented_columns() -> None:
    client = FakeClient()
    frame = pd.DataFrame({"ticker": ["AAA"], "time": [datetime(2024, 1, 1)]})
    try:
        write_dropped_returns(client, "sha256:s", frame)
    except ValueError as exc:
        assert "close_prev" in str(exc)
    else:  # pragma: no cover - the assertion above is the contract
        raise AssertionError("a partial frame must be rejected")


def test_read_returns_a_normalized_frame() -> None:
    client = FakeClient(frame=_dropped())

    frame = read_dropped_returns(client, "sha256:s")

    assert list(frame.columns) == list(DROPPED_COLUMNS)
    assert str(frame["time"].dtype).endswith("UTC]")
    assert frame["close"].iloc[0] == 200.0
    sql, parameters = client.calls[-1][1], client.calls[-1][2]
    assert "FROM dropped_returns FINAL" in sql
    assert "ORDER BY ticker, time" in sql
    assert parameters == {"sample_id": "sha256:s"}


def test_read_empty_journal_returns_the_documented_columns() -> None:
    client = FakeClient(frame=pd.DataFrame())
    frame = read_dropped_returns(client, "sha256:s")
    assert frame.empty
    assert list(frame.columns) == list(DROPPED_COLUMNS)
