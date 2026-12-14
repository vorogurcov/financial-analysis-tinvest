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

from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from t_tech.invest import ShareType

from tinvest.clickhouse import publish as publish_module
from tinvest.clickhouse.candles import (
    candle_state,
    count_candles,
    read_candles_bulk,
    read_candles_daily,
    write_candles_daily,
)
from tinvest.clickhouse.catalog import (
    included_tickers,
    latest_catalog_id,
    publish_catalog,
    read_catalog,
    read_fetch_errors,
)
from tinvest.clickhouse.client import get_client, reset_client
from tinvest.clickhouse.config import ClickHouseSettings
from tinvest.clickhouse.errors import CatalogNotFound, ClickHouseStoreError, SampleNotFound
from tinvest.clickhouse.identity import catalog_content_id, sample_content_id
from tinvest.clickhouse.journals import read_dropped_returns, write_dropped_returns
from tinvest.execution.model import SampleBundle, SampleKey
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
from tinvest.client.frames import CandleFrame
from tinvest.market import ingest as ingest_module
from tinvest.market import service as service_module
from tinvest.market.service import MarketService
from tinvest.research.panel import PanelFrame, equal_weight_market
from tinvest.research.universe import UniverseFrame, moscow_today

pytestmark = pytest.mark.clickhouse

_TABLES = (
    "panel_daily",
    "market_daily",
    "sample_publications",
    "ch_schema_migrations",
    "candles_daily",
    "universe_catalog",
    "universe_builds",
    "fetch_errors",
    "dropped_returns",
)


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
    versions = applied_versions(client)
    assert "0001_initial" in versions
    assert "0002_market_source" in versions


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


# ----------------------------------------------------------------------
# layer 1: candles and catalog


def _candles_frame(
    ticker: str,
    n_days: int = 40,
    *,
    seed: int = 0,
    end: str | None = None,
) -> CandleFrame:
    del ticker
    times = pd.bdate_range(end=end or "2024-06-28", periods=n_days, tz="UTC")
    rng = np.random.default_rng(seed)
    close = 100.0 + np.cumsum(rng.normal(0.0, 0.5, n_days))
    frame = pd.DataFrame(
        {
            "time": times,
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n_days, 1000, dtype="int64"),
        }
    )
    return CandleFrame.build(frame)


def _card(ticker: str, *, included: bool) -> dict[str, object]:
    return {
        "ticker": ticker,
        "figi": f"FIGI_{ticker}",
        "name": f"Name {ticker}",
        "class_code": "TQBR",
        "currency": "rub",
        "country_of_risk": "RU",
        "lot": 1,
        "sector": "energy",
        "share_type": "common",
        "issue_size": 1_000,
        "nominal": 1.0,
        "div_yield_flag": False,
        "liquidity_flag": True,
        "short_enabled_flag": True,
        "ipo_date": "2010-01-01T00:00:00+00:00",
        "included": included,
        "exclude_reason": "" if included else "too_few_bars",
    }


def _catalog(tickers: tuple[str, ...], *, included: tuple[str, ...] = ()) -> UniverseFrame:
    frame = pd.DataFrame(
        [_card(ticker, included=ticker in included) for ticker in tickers]
    )
    # Nanoseconds: that is what the reader returns, so the round trip compares
    # equal without weakening the dtype assertions.
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True).astype(
        "datetime64[ns, UTC]"
    )
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def test_candles_roundtrip_upsert_and_class_code(ch: ClickHouseSettings) -> None:
    client = get_client()
    frame = _candles_frame("CHTEST", 40)

    assert write_candles_daily(client, "CHTEST", frame) == 40
    stored = read_candles_daily(client, "CHTEST")
    assert len(stored) == 40
    assert stored["volume"].dtype == "int64"
    assert str(stored["time"].dtype).endswith("UTC]")
    state = candle_state(client, "CHTEST")
    assert state.n_rows == 40
    assert state.max_time == pd.Timestamp(frame["time"].iloc[-1]).to_pydatetime()

    # A re-fetched last bar replaces the stored one (FINAL collapses versions).
    replacement = pd.DataFrame(frame.tail(1))
    replacement["close"] = float(replacement["close"].iloc[0]) + 5.0
    write_candles_daily(client, "CHTEST", CandleFrame.build(replacement))
    assert count_candles(client, ticker="CHTEST") == 40
    assert read_candles_daily(client, "CHTEST")["close"].iloc[-1] == pytest.approx(
        frame["close"].iloc[-1] + 5.0
    )

    # class_code is part of the key: another board is a separate series.
    write_candles_daily(client, "CHTEST", frame, class_code="TQTF")
    assert count_candles(client, ticker="CHTEST") == 40
    assert count_candles(client, ticker="CHTEST", class_code="TQTF") == 40
    bulk = read_candles_bulk(client, ["CHTEST", "MISSING"])
    assert set(bulk) == {"CHTEST"}
    assert len(bulk["CHTEST"]) == 40


def test_catalog_roundtrip_latest_and_parallel_portfolios(ch: ClickHouseSettings) -> None:
    client = get_client()
    first = _catalog(("CAAA", "CBBB"), included=("CAAA",))
    first_id = catalog_content_id(first)
    publish_catalog(
        client,
        first,
        tickers=("CAAA", "CBBB"),
        min_bars=252,
        fetch_errors=[
            {"ticker": "CBBB", "figi": "FIGI_CBBB", "stage": "topup", "error": "boom"}
        ],
    )

    stored = read_catalog(client, catalog_id=first_id)
    pd.testing.assert_frame_equal(
        pd.DataFrame(stored).reset_index(drop=True),
        pd.DataFrame(first).reset_index(drop=True),
    )
    assert latest_catalog_id(client) == first_id
    assert [item["ticker"] for item in included_tickers(client=client)] == ["CAAA"]
    errors = read_fetch_errors(client, catalog_id=first_id)
    assert list(errors["ticker"]) == ["CBBB"]
    assert list(errors["stage"]) == ["topup"]

    # A second portfolio does not overwrite the first snapshot.
    second = _catalog(("CCCC",), included=("CCCC",))
    second_id = catalog_content_id(second)
    publish_catalog(client, second, tickers=("CCCC",), min_bars=252, fetch_errors=[])
    assert latest_catalog_id(client) == second_id
    assert {str(value) for value in read_catalog(client, catalog_id=first_id)["ticker"]} == {
        "CAAA",
        "CBBB",
    }
    with pytest.raises(CatalogNotFound):
        read_catalog(client, catalog_id="sha256:does-not-exist")


def test_dropped_returns_roundtrip(ch: ClickHouseSettings) -> None:
    client = get_client()
    dropped = pd.DataFrame(
        {
            "ticker": ["DAAA"],
            "time": pd.to_datetime(["2024-01-02"], utc=True),
            "close_prev": [100.0],
            "close": [200.0],
            "simple_return": [1.0],
            "reason": ["abs_simple_return_gt_0.5"],
        }
    )
    assert write_dropped_returns(client, "sha256:dropped", dropped) == 1
    stored = read_dropped_returns(client, "sha256:dropped")
    assert len(stored) == 1
    assert stored["close"].iloc[0] == pytest.approx(200.0)
    assert str(stored["time"].dtype).endswith("UTC]")
    assert read_dropped_returns(client, "sha256:absent").empty


def test_panel_built_from_candles_survives_read_back(ch: ClickHouseSettings) -> None:
    client = get_client()
    tickers = ("PAAA", "PBBB", "PCCC")
    for index, ticker in enumerate(tickers):
        write_candles_daily(client, ticker, _candles_frame(ticker, 40, seed=index))

    catalog = _catalog(tickers, included=tickers)
    service = MarketService(client_factory=lambda: client)
    panel, dropped = service._collect_panel(
        client,
        catalog,
        return_jump=0.5,
        today=date(2030, 1, 1),
    )
    assert isinstance(panel, PanelFrame)
    assert set(panel["ticker"]) == set(tickers)
    assert dropped.empty

    bundle = SampleBundle(
        key=SampleKey(
            as_of=date(2030, 1, 1),
            min_bars=252,
            return_jump=0.5,
            refresh=False,
            tickers=tickers,
            start=date(2030, 1, 1),
            end=date(2030, 1, 31),
        ),
        universe=catalog,
        panel=panel,
        market=equal_weight_market(panel),
    )
    sample_id = sample_content_id(bundle)
    assert publish_sample(bundle)

    bundle.panel = read_panel(sample_id=sample_id)
    bundle.market = read_market(sample_id=sample_id)
    # A3: the analytics consume frames read from ClickHouse; the identity must
    # not drift through the round trip.
    assert sample_content_id(bundle) == sample_id


class _FakeInstruments:
    def __init__(self, shares: list[SimpleNamespace]) -> None:
        self._shares = shares

    def shares(self, instrument_status: object) -> SimpleNamespace:
        del instrument_status
        return SimpleNamespace(instruments=self._shares)


class _FakeApi:
    def __init__(self, shares: list[SimpleNamespace]) -> None:
        self.instruments = _FakeInstruments(shares)

    def __enter__(self) -> "_FakeApi":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _fake_share(ticker: str) -> SimpleNamespace:
    return SimpleNamespace(
        ticker=ticker,
        figi=f"FIGI_{ticker}",
        name=f"Name {ticker}",
        class_code="TQBR",
        currency="rub",
        country_of_risk="RU",
        lot=1,
        sector="energy",
        share_type=ShareType.SHARE_TYPE_COMMON,
        issue_size=1_000,
        nominal=SimpleNamespace(units=1, nano=0),
        div_yield_flag=False,
        liquidity_flag=True,
        short_enabled_flag=True,
        ipo_date=datetime(2010, 1, 1, tzinfo=timezone.utc),
        otc_flag=False,
        blocked_tca_flag=False,
        for_qual_investor_flag=False,
        api_trade_available_flag=True,
        buy_available_flag=True,
        sell_available_flag=True,
    )


def test_cold_start_builds_everything_without_market_files(
    ch: ClickHouseSettings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tickers = ("COLD1", "COLD2")
    end = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=3)).normalize()
    frames = {
        ticker: _candles_frame(ticker, 400, seed=index, end=str(end.date()))
        for index, ticker in enumerate(tickers)
    }

    monkeypatch.setattr(
        service_module,
        "Client",
        lambda token: _FakeApi([_fake_share(ticker) for ticker in tickers]),
    )
    monkeypatch.setattr(
        ingest_module,
        "fetch_candles",
        lambda token, config, *, allow_empty, since, until=None: frames[str(config.ticker)],
    )
    monkeypatch.setattr(ingest_module, "_sleep", lambda seconds: None)
    monkeypatch.chdir(tmp_path)

    service = MarketService()
    bundle = service.build_sample(
        "token",
        SampleKey(
            as_of=moscow_today(),
            min_bars=252,
            return_jump=0.5,
            refresh=False,
            tickers=tickers,
            start=moscow_today() - timedelta(days=730),
            end=moscow_today(),
        ),
    )

    assert not bundle.universe.empty
    assert set(bundle.universe.loc[bundle.universe["included"], "ticker"]) == set(tickers)
    assert not bundle.panel.empty
    assert not bundle.market.empty
    assert bundle.sample_id is not None
    assert bundle.artifacts
    assert [item["ticker"] for item in included_tickers(client=get_client())] == list(tickers)
    assert not (tmp_path / "data" / "processed").exists()
