"""Catalog layer: snapshot round trip, latest resolution and the API feed."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse import catalog as catalog_module
from tinvest.clickhouse.catalog import (
    included_tickers,
    latest_catalog_id,
    publish_catalog,
    read_catalog,
    read_fetch_errors,
)
from tinvest.clickhouse.errors import (
    CatalogNotFound,
    ClickHouseDisabled,
    ClickHouseUnavailable,
)
from tinvest.clickhouse.identity import catalog_content_id
from tinvest.research.universe import UniverseFrame


class FakeClient:
    def __init__(
        self,
        *,
        latest: str | None = None,
        catalog: pd.DataFrame | None = None,
        errors: pd.DataFrame | None = None,
        build_exists: bool = True,
    ) -> None:
        self.latest = latest
        self.catalog = catalog if catalog is not None else pd.DataFrame()
        self.errors = errors if errors is not None else pd.DataFrame()
        self.build_exists = build_exists
        self.calls: list[tuple[str, str, Any]] = []

    def insert_df(self, table: str, frame: pd.DataFrame) -> None:
        self.calls.append(("insert_df", table, frame))

    def insert(
        self,
        table: str,
        rows: list[list[Any]],
        column_names: list[str] | None = None,
    ) -> None:
        self.calls.append(("insert", table, (rows, column_names)))

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> Any:
        self.calls.append(("query", sql, parameters))
        if "ORDER BY built_at" in sql:
            return SimpleNamespace(
                result_rows=[] if self.latest is None else [(self.latest,)]
            )
        if "count()" in sql and "universe_builds" in sql:
            return SimpleNamespace(result_rows=[(1 if self.build_exists else 0,)])
        raise AssertionError(f"unexpected SQL: {sql}")

    def query_df(self, sql: str, parameters: dict[str, Any] | None = None) -> pd.DataFrame:
        self.calls.append(("query_df", sql, parameters))
        if "FROM universe_catalog" in sql:
            return self.catalog.copy()
        if "FROM fetch_errors" in sql:
            return self.errors.copy()
        raise AssertionError(f"unexpected SQL: {sql}")


def _card(ticker: str, *, included: bool, reason: str = "") -> dict[str, object]:
    return {
        "ticker": ticker,
        "figi": f"FIGI_{ticker}",
        "name": f"Name {ticker}",
        "class_code": "TQBR",
        "currency": "rub",
        "country_of_risk": "RU",
        "lot": 10,
        "sector": "energy",
        "share_type": "common",
        "issue_size": 1_000,
        "nominal": 1.5,
        "div_yield_flag": True,
        "liquidity_flag": False,
        "short_enabled_flag": True,
        "ipo_date": "2010-01-01T00:00:00+00:00",
        "included": included,
        "exclude_reason": reason,
    }


def _catalog(*, empty: bool = False) -> UniverseFrame:
    if empty:
        return UniverseFrame.blank()
    frame = pd.DataFrame(
        [
            _card("AAA", included=True),
            _card("BBB", included=False, reason="too_few_bars"),
        ]
    )
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def _raw_catalog() -> pd.DataFrame:
    """What the driver returns: naive UTC, UInt8 flags, int32 lot."""
    return pd.DataFrame(
        {
            "catalog_id": ["sha256:cat"] * 2,
            "ticker": ["AAA", "BBB"],
            "figi": ["FIGI_AAA", "FIGI_BBB"],
            "name": ["Name AAA", "Name BBB"],
            "class_code": ["TQBR", "TQBR"],
            "currency": ["rub", "rub"],
            "country_of_risk": ["RU", "RU"],
            "lot": np.array([10, 20], dtype="int32"),
            "sector": ["energy", "banks"],
            "share_type": ["common", "preferred"],
            "issue_size": np.array([1_000, 2_000], dtype="int64"),
            "nominal": [1.5, 2.5],
            "div_yield_flag": np.array([1, 0], dtype="uint8"),
            "liquidity_flag": np.array([1, 1], dtype="uint8"),
            "short_enabled_flag": np.array([0, 1], dtype="uint8"),
            "ipo_date": [datetime(2010, 1, 1), datetime(2011, 1, 1)],
            "included": np.array([1, 0], dtype="uint8"),
            "exclude_reason": ["", "too_few_bars"],
        }
    )


def _inserted(client: FakeClient, table: str) -> pd.DataFrame:
    for kind, name, payload in reversed(client.calls):
        if kind == "insert_df" and name == table:
            return payload
    raise AssertionError(f"{table} was not inserted")


def test_publish_catalog_writes_snapshot_then_registry() -> None:
    client = FakeClient()
    catalog = _catalog()

    artifacts = publish_catalog(
        client,
        catalog,
        tickers=("AAA", "BBB"),
        min_bars=252,
        fetch_errors=[],
    )

    assert [artifact["table"] for artifact in artifacts] == [
        "universe_catalog",
        "universe_builds",
    ]
    rows = _inserted(client, "universe_catalog")
    assert rows["catalog_id"].iloc[0] == catalog_content_id(catalog)
    assert rows["lot"].dtype == "int32"
    assert rows["ipo_date"].dtype == "datetime64[ns, UTC]"
    assert rows["included"].tolist() == [True, False]

    registry_payload = [
        payload
        for kind, table, payload in client.calls
        if kind == "insert" and table == "universe_builds"
    ][0]
    rows, columns = registry_payload
    assert columns == [
        "catalog_id",
        "tickers",
        "min_bars",
        "n_tickers",
        "n_included",
        "content_schema",
        "built_by",
    ]
    catalog_id, tickers, min_bars, n_tickers, n_included, schema, built_by = rows[0]
    assert catalog_id == catalog_content_id(catalog)
    assert tickers == ["AAA", "BBB"]
    assert (min_bars, n_tickers, n_included, schema) == (252, 2, 1, 1)
    assert ":" in built_by


def test_publish_empty_catalog_writes_no_rows_but_records_the_build() -> None:
    client = FakeClient()

    artifacts = publish_catalog(
        client,
        UniverseFrame.blank(),
        tickers=("AAA",),
        min_bars=252,
        fetch_errors=[],
    )

    assert [artifact["table"] for artifact in artifacts] == [
        "universe_catalog",
        "universe_builds",
    ]
    assert artifacts[0]["rows"] == 0
    assert all(
        not (kind == "insert_df" and table == "universe_catalog")
        for kind, table, _ in [(c[0], c[1], c[2]) for c in client.calls]
    )
    registry = [c for c in client.calls if c[0] == "insert" and c[1] == "universe_builds"]
    assert len(registry) == 1
    rows = registry[0][2][0]
    assert rows[0][3] == 0 and rows[0][4] == 0


def test_publish_catalog_journals_fetch_errors() -> None:
    client = FakeClient()

    publish_catalog(
        client,
        _catalog(),
        tickers=("AAA", "BBB"),
        min_bars=252,
        fetch_errors=[
            {"ticker": "BBB", "figi": "FIGI_BBB", "stage": "topup", "error": "boom"}
        ],
    )

    journal = [c for c in client.calls if c[0] == "insert" and c[1] == "fetch_errors"]
    assert len(journal) == 1
    rows, columns = journal[0][2]
    assert columns == ["catalog_id", "ticker", "figi", "stage", "error"]
    catalog_id, ticker, figi, stage, error = rows[0]
    assert catalog_id == catalog_content_id(_catalog())
    assert (ticker, figi, stage, error) == ("BBB", "FIGI_BBB", "topup", "boom")


def test_read_catalog_normalizes_types_like_the_file_reader() -> None:
    client = FakeClient(catalog=_raw_catalog())

    catalog = read_catalog(client, catalog_id="sha256:cat")

    assert isinstance(catalog, UniverseFrame)
    assert list(catalog.columns) == list(UniverseFrame.__annotations__)
    assert catalog["lot"].dtype == "int64"
    assert catalog["issue_size"].dtype == "int64"
    assert catalog["nominal"].dtype == "float64"
    assert str(catalog["ipo_date"].dtype).endswith("UTC]")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        assert catalog[flag].dtype == bool
    for column in ("ticker", "figi", "name", "class_code", "currency",
                   "country_of_risk", "sector", "share_type", "exclude_reason"):
        assert catalog[column].map(lambda value: isinstance(value, str)).all()
    assert catalog["included"].tolist() == [True, False]
    sql, parameters = client.calls[-1][1], client.calls[-1][2]
    assert "FROM universe_catalog FINAL" in sql
    assert "ORDER BY ticker" in sql
    assert parameters == {"catalog_id": "sha256:cat"}


def test_read_catalog_resolves_the_latest_build() -> None:
    client = FakeClient(latest="sha256:latest", catalog=_raw_catalog())

    read_catalog(client)

    assert client.calls[0][1].startswith("SELECT catalog_id")
    assert client.calls[-1][2] == {"catalog_id": "sha256:latest"}


def test_read_catalog_with_no_builds_is_blank() -> None:
    client = FakeClient(latest=None)
    catalog = read_catalog(client)
    assert catalog.empty
    assert len(client.calls) == 1


def test_read_catalog_unknown_id_raises() -> None:
    client = FakeClient(catalog=pd.DataFrame(), build_exists=False)
    with pytest.raises(CatalogNotFound):
        read_catalog(client, catalog_id="sha256:missing")


def test_read_catalog_empty_snapshot_with_a_build_is_blank() -> None:
    # An empty catalog writes the registry row but no snapshot rows: that is a
    # legitimate empty catalog, not a missing id.
    client = FakeClient(catalog=pd.DataFrame(), build_exists=True)
    catalog = read_catalog(client, catalog_id="sha256:empty")
    assert isinstance(catalog, UniverseFrame)
    assert catalog.empty


def test_latest_catalog_id() -> None:
    assert latest_catalog_id(FakeClient(latest="sha256:x")) == "sha256:x"
    assert latest_catalog_id(FakeClient(latest=None)) is None


def test_included_tickers_filters_and_sorts() -> None:
    client = FakeClient(latest="sha256:cat", catalog=_raw_catalog().iloc[::-1])

    assert included_tickers(client=client) == [
        {"ticker": "AAA", "name": "Name AAA", "sector": "energy"}
    ]


def test_included_tickers_empty_catalog_is_an_empty_list() -> None:
    assert included_tickers(client=FakeClient(latest=None)) == []


def test_included_tickers_propagates_store_failures(monkeypatch) -> None:
    def disabled():
        raise ClickHouseDisabled("TINVEST_CLICKHOUSE_HOST is empty")

    monkeypatch.setattr(catalog_module, "get_client", disabled)
    with pytest.raises(ClickHouseDisabled):
        included_tickers()

    def unreachable():
        raise ClickHouseUnavailable("ClickHouse is unreachable")

    monkeypatch.setattr(catalog_module, "get_client", unreachable)
    with pytest.raises(ClickHouseUnavailable):
        included_tickers()


def test_read_fetch_errors_parses_timestamps() -> None:
    errors = pd.DataFrame(
        {
            "ticker": ["BBB"],
            "figi": ["FIGI_BBB"],
            "stage": ["topup"],
            "error": ["boom"],
            "occurred_at": [datetime(2024, 1, 1)],
        }
    )
    client = FakeClient(latest="sha256:cat", errors=errors)

    frame = read_fetch_errors(client)

    assert list(frame.columns) == ["ticker", "figi", "stage", "error", "occurred_at"]
    assert str(frame["occurred_at"].dtype).endswith("UTC]")
    assert frame["ticker"].tolist() == ["BBB"]


def test_read_fetch_errors_without_catalog_is_an_empty_frame() -> None:
    client = FakeClient(latest=None)
    frame = read_fetch_errors(client)
    assert frame.empty
    assert list(frame.columns) == ["ticker", "figi", "stage", "error", "occurred_at"]
