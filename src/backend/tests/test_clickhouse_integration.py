"""Integration tests against a real ClickHouse server.

Run with a dedicated test database::

    TINVEST_TEST_CLICKHOUSE_HOST=localhost \
    TINVEST_TEST_CLICKHOUSE_PORT=8123 \
    TINVEST_TEST_CLICKHOUSE_USER=tinvest \
    TINVEST_TEST_CLICKHOUSE_PASSWORD=tinvest \
    TINVEST_TEST_CLICKHOUSE_DB=tinvest_test \
    uv run pytest -m clickhouse

Without ``TINVEST_TEST_CLICKHOUSE_HOST`` every test is skipped, so the default
suite stays hermetic. The session fixture drops the four tables in the test
database and recreates the schema once, which also makes repeated runs
independent.
"""

from __future__ import annotations

import os
import time
from typing import Any

import pandas as pd
import pytest

from tinvest.clickhouse import publish as publish_module
from tinvest.clickhouse.client import get_client, reset_client
from tinvest.clickhouse.config import ClickHouseSettings
from tinvest.clickhouse.errors import ClickHouseStoreError, SampleNotFound
from tinvest.clickhouse.identity import sample_content_id
from tinvest.clickhouse.migrate import applied_versions, ensure_schema
from tinvest.clickhouse.publish import publish_sample
from tinvest.clickhouse.reader import (
    count_rows,
    is_published,
    read_market,
    read_panel,
    read_publications,
    resolve_active_sample,
)

pytestmark = pytest.mark.clickhouse

_TABLES = ("panel_daily", "market_daily", "sample_publications", "ch_schema_migrations")


def _server_settings() -> ClickHouseSettings | None:
    host = os.getenv("TINVEST_TEST_CLICKHOUSE_HOST", "").strip()
    if not host:
        return None
    return ClickHouseSettings(
        host=host,
        port=int(os.getenv("TINVEST_TEST_CLICKHOUSE_PORT", "8123")),
        user=os.getenv("TINVEST_TEST_CLICKHOUSE_USER", "default").strip() or "default",
        password=os.getenv("TINVEST_TEST_CLICKHOUSE_PASSWORD", ""),
        database=os.getenv("TINVEST_TEST_CLICKHOUSE_DB", "tinvest_test").strip()
        or "tinvest_test",
    )


@pytest.fixture(scope="session")
def ch_schema() -> None:
    settings = _server_settings()
    if settings is None:
        pytest.skip("TINVEST_TEST_CLICKHOUSE_HOST is not set")
    client = get_client(settings)
    try:
        for table in _TABLES:
            client.command(f"DROP TABLE IF EXISTS {table}")
        ensure_schema(client)
    finally:
        client.close()


@pytest.fixture()
def ch(ch_schema: None, monkeypatch: pytest.MonkeyPatch) -> ClickHouseSettings:
    settings = _server_settings()
    assert settings is not None
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", settings.host)
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PORT", str(settings.port))
    monkeypatch.setenv("TINVEST_CLICKHOUSE_USER", settings.user)
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PASSWORD", settings.password)
    monkeypatch.setenv("TINVEST_CLICKHOUSE_DB", settings.database)
    reset_client()
    try:
        yield settings
    finally:
        reset_client()


def test_ensure_schema_is_idempotent(ch: ClickHouseSettings) -> None:
    client = get_client()

    assert ensure_schema(client) == []
    assert "0001_initial" in applied_versions(client)


def test_publish_and_read_roundtrip(ch: ClickHouseSettings, make_bundle) -> None:
    bundle = make_bundle(seed=1, n_days=12)
    before = pd.DataFrame(bundle.panel)
    sample_id = sample_content_id(bundle)
    time.sleep(0.02)  # keep the active-snapshot assertion deterministic

    artifacts = publish_sample(bundle)

    assert [artifact["table"] for artifact in artifacts] == [
        "panel_daily",
        "market_daily",
        "sample_publications",
    ]
    assert resolve_active_sample() == sample_id

    panel = read_panel()
    assert len(panel) == len(before)
    assert set(panel["ticker"]) == {"AAA", "BBB", "CCC"}
    assert panel["volume"].dtype == "int64"
    assert panel["lot"].dtype == "int64"
    assert str(panel["time"].dtype).endswith("UTC]")

    nan_before = set(
        zip(
            before.loc[before["log_return"].isna(), "ticker"],
            before.loc[before["log_return"].isna(), "time"],
        )
    )
    nan_after = set(
        zip(
            panel.loc[panel["log_return"].isna(), "ticker"],
            panel.loc[panel["log_return"].isna(), "time"],
        )
    )
    assert nan_after == nan_before

    market = read_market()
    assert len(market) == len(bundle.market)
    assert market["n_names"].dtype == "int64"


def test_publish_twice_is_idempotent(ch: ClickHouseSettings, make_bundle) -> None:
    bundle = make_bundle(seed=2)
    sample_id = sample_content_id(bundle)

    assert publish_sample(bundle)
    counts = count_rows(sample_id=sample_id)
    assert counts == {"panel": len(bundle.panel), "market": len(bundle.market)}

    assert publish_sample(bundle) == []
    assert count_rows(sample_id=sample_id) == counts
    publications = read_publications()
    assert int((publications["sample_id"] == sample_id).sum()) == 1


def test_changed_sample_creates_a_new_snapshot(ch: ClickHouseSettings, make_bundle) -> None:
    first = make_bundle(seed=3, close_shift=0.0)
    second = make_bundle(seed=3, close_shift=5.0)
    first_id = sample_content_id(first)
    second_id = sample_content_id(second)
    assert first_id != second_id

    publish_sample(first)
    time.sleep(0.02)
    publish_sample(second)

    assert resolve_active_sample() == second_id
    assert len(read_panel(sample_id=first_id)) == len(first.panel)
    changed = read_panel(sample_id=second_id)
    assert len(changed) == len(second.panel)
    assert changed["close"].max() > pd.DataFrame(first.panel)["close"].max()


def test_unknown_sample_raises(ch: ClickHouseSettings) -> None:
    with pytest.raises(SampleNotFound):
        read_panel(sample_id="sha256:does-not-exist")


def test_filters_cut_exactly(ch: ClickHouseSettings, make_bundle) -> None:
    bundle = make_bundle(seed=4, n_days=12)
    publish_sample(bundle)
    sample_id = sample_content_id(bundle)
    times = sorted(pd.DataFrame(bundle.panel)["time"].unique())
    start, end = times[3], times[7]

    window = read_panel(sample_id=sample_id, start=start, end=end)
    assert len(window) == 3 * 5
    assert window["time"].min() == start
    assert window["time"].max() == end

    single = read_panel(sample_id=sample_id, tickers=["AAA"])
    assert len(single) == 12
    assert set(single["ticker"]) == {"AAA"}

    assert read_panel(sample_id=sample_id, tickers=[]).empty


def test_count_rows_matches_the_sample(ch: ClickHouseSettings, make_bundle) -> None:
    bundle = make_bundle(seed=5)
    publish_sample(bundle)
    counts = count_rows(sample_id=sample_content_id(bundle))
    assert counts == {"panel": len(bundle.panel), "market": len(bundle.market)}


def test_partial_publication_recovers_on_the_next_attempt(
    ch: ClickHouseSettings, make_bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = make_bundle(seed=6)
    sample_id = sample_content_id(bundle)
    real_register = publish_module._register_publication

    def die(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("process died before the registry row")

    monkeypatch.setattr(publish_module, "_register_publication", die)
    with pytest.raises(ClickHouseStoreError):
        publish_sample(bundle)
    assert is_published(sample_id) is False

    monkeypatch.setattr(publish_module, "_register_publication", real_register)
    assert publish_sample(bundle)
    assert is_published(sample_id) is True
    assert count_rows(sample_id=sample_id) == {
        "panel": len(bundle.panel),
        "market": len(bundle.market),
    }
