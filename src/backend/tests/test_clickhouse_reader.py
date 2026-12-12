"""Reader conversion and resolution, against a fake client (no server)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse import reader
from tinvest.clickhouse.errors import ClickHouseDisabled, SampleNotFound
from tinvest.research.panel import MarketFrame, PanelFrame


class FakeClient:
    def __init__(
        self,
        *,
        active: str | None = None,
        published: bool = True,
        panel: pd.DataFrame | None = None,
        market: pd.DataFrame | None = None,
        publications: pd.DataFrame | None = None,
        counts: tuple[int, int] = (0, 0),
    ) -> None:
        self.active = active
        self.published = published
        self.panel_frame = panel
        self.market_frame = market
        self.publications_frame = publications
        self.counts = counts
        self.queries: list[tuple[str, dict[str, Any] | None]] = []

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> Any:
        self.queries.append((sql, parameters))
        if "count()" in sql and "sample_publications" in sql:
            return SimpleNamespace(result_rows=[(1 if self.published else 0,)])
        if "ORDER BY published_at" in sql:
            return SimpleNamespace(
                result_rows=[] if self.active is None else [(self.active,)]
            )
        if "panel_rows" in sql:
            return SimpleNamespace(result_rows=[self.counts])
        raise AssertionError(f"unexpected SQL: {sql}")

    def query_df(self, sql: str, parameters: dict[str, Any] | None = None) -> pd.DataFrame:
        self.queries.append((sql, parameters))
        if "panel_daily" in sql:
            assert self.panel_frame is not None
            return self.panel_frame.copy()
        if "market_daily" in sql:
            assert self.market_frame is not None
            return self.market_frame.copy()
        if "sample_publications" in sql:
            assert self.publications_frame is not None
            return self.publications_frame.copy()
        raise AssertionError(f"unexpected SQL: {sql}")


def _panel_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ticker": ["AAA", "BBB"],
            "time": pd.to_datetime(["2024-01-01", "2024-01-02"], utc=True),
            "open": [100.0, 101.0],
            "high": [102.0, 103.0],
            "low": [99.0, 100.0],
            "close": [101.0, 102.0],
            "volume": np.array([10, 20], dtype="int32"),
            "lot": np.array([1, 2], dtype="int32"),
            "sector": ["Tech", "Tech"],
            "share_type": ["1", "1"],
            "log_return": [None, 0.5],
        }
    )


def _market_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": pd.to_datetime(["2024-01-01", "2024-01-02"], utc=True),
            "market_return": [0.1, 0.2],
            "n_names": np.array([2, 2], dtype="int32"),
        }
    )


def _client(**kwargs: Any) -> FakeClient:
    kwargs.setdefault("panel", _panel_frame())
    kwargs.setdefault("market", _market_frame())
    return FakeClient(**kwargs)


def test_read_panel_returns_a_validated_frame() -> None:
    client = _client(active="sha256:active")

    panel = reader.read_panel(sample_id="sha256:active", client=client)

    assert isinstance(panel, PanelFrame)
    assert len(panel) == 2
    assert panel["volume"].dtype == "int64"
    assert panel["lot"].dtype == "int64"
    assert str(panel["time"].dtype).endswith("UTC]")
    assert np.isnan(panel.loc[0, "log_return"])
    assert panel.loc[1, "log_return"] == pytest.approx(0.5)
    assert panel["ticker"].map(lambda value: isinstance(value, str)).all()


def test_read_market_returns_a_validated_frame() -> None:
    client = _client(active="sha256:active")

    market = reader.read_market(sample_id="sha256:active", client=client)

    assert isinstance(market, MarketFrame)
    assert market["n_names"].dtype == "int64"
    assert str(market["time"].dtype).endswith("UTC]")


def test_explicit_missing_sample_raises() -> None:
    client = _client(published=False)
    with pytest.raises(SampleNotFound):
        reader.read_panel(sample_id="sha256:missing", client=client)


def test_empty_tickers_short_circuit() -> None:
    client = _client(active="sha256:active")
    panel = reader.read_panel(tickers=[], client=client)
    assert isinstance(panel, PanelFrame)
    assert panel.empty
    assert client.queries == []


def test_active_sample_is_resolved_and_parameterized() -> None:
    client = _client(active="sha256:active")
    start = datetime(2024, 1, 1)
    end = datetime(2024, 1, 2, tzinfo=timezone.utc)

    reader.read_panel(
        tickers=["AAA"],
        start=start,
        end=end,
        client=client,
    )

    sql, parameters = client.queries[-1]
    assert parameters is not None
    assert parameters["sid"] == "sha256:active"
    assert parameters["tickers"] == ["AAA"]
    assert parameters["start"] == datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert parameters["end"] == end
    assert "time >= {start:DateTime64(3)}" in sql
    assert "time <= {end:DateTime64(3)}" in sql
    assert "ticker IN {tickers:Array(String)}" in sql


def test_empty_registry_returns_blank() -> None:
    client = _client(active=None)
    assert reader.read_panel(client=client).empty
    assert reader.read_market(client=client).empty


def test_count_rows_without_active_sample_does_not_touch_tables() -> None:
    client = _client(active=None)
    assert reader.count_rows(client=client) == {"panel": 0, "market": 0}
    assert all("panel_rows" not in sql for sql, _ in client.queries)


def test_count_rows_returns_both_counts() -> None:
    client = _client(active="sha256:active", counts=(10, 4))
    assert reader.count_rows(client=client) == {"panel": 10, "market": 4}


def test_read_publications_parses_timestamps() -> None:
    publications = pd.DataFrame(
        {
            "sample_id": ["sha256:a"],
            "sample_fingerprint": ["sha256:f"],
            "return_jump": [0.5],
            "n_tickers": [3],
            "n_rows": [36],
            "panel_start": [datetime(2024, 1, 1, tzinfo=timezone.utc)],
            "panel_end": [datetime(2024, 1, 3, tzinfo=timezone.utc)],
            "content_schema": [1],
            "published_by": ["host:1"],
            "published_at": [datetime(2024, 1, 4, tzinfo=timezone.utc)],
        }
    )
    client = _client(publications=publications)

    frame = reader.read_publications(client=client)

    assert list(frame["sample_id"]) == ["sha256:a"]
    assert str(frame["published_at"].dtype).endswith("UTC]")


def test_disabled_store_raises_on_explicit_read() -> None:
    # The autouse fixture guarantees the env host is empty here.
    with pytest.raises(ClickHouseDisabled):
        reader.read_panel()
