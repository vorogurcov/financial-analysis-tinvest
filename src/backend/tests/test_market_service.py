"""MarketService orchestration: one build, one writer, read-back and warnings."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from t_tech.invest import ShareType

from tinvest.clickhouse.errors import ClickHouseDisabled, ClickHouseUnavailable
from tinvest.client.frames import CandleFrame
from tinvest.execution.model import SampleBundle, SampleKey
from tinvest.market import service as service_module
from tinvest.market.service import MarketService
from tinvest.research.panel import MarketFrame, PanelFrame, equal_weight_market
from tinvest.research.universe import UniverseFrame

TODAY = date(2024, 6, 1)
INCLUDED = ("AAA", "BBB")
MIN_BARS = 252


# ----------------------------------------------------------------------
# fixtures


def _candles(rows: int = 300, *, start: str = "2023-01-02", seed: int = 0) -> CandleFrame:
    times = pd.bdate_range(start=start, periods=rows, tz="UTC")
    step = 0.1 + 0.01 * seed
    close = 100.0 + np.arange(rows, dtype=float) * step
    return CandleFrame.build(
        pd.DataFrame(
            {
                "time": times,
                "open": close,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": np.full(rows, 1000, dtype="int64"),
            }
        )
    )


def _card(ticker: str, *, included: bool = True, reason: str = "") -> dict[str, object]:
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
        "nominal": 1.0,
        "div_yield_flag": False,
        "liquidity_flag": True,
        "short_enabled_flag": True,
        "ipo_date": "2010-01-01T00:00:00+00:00",
        "included": included,
        "exclude_reason": reason,
    }


def _catalog(tickers: tuple[str, ...] = INCLUDED) -> UniverseFrame:
    frame = pd.DataFrame([_card(ticker) for ticker in tickers])
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def _panel(tickers: tuple[str, ...] = INCLUDED) -> PanelFrame:
    parts = []
    for offset, ticker in enumerate(tickers):
        frame = pd.DataFrame(_candles(rows=300, seed=offset))
        frame["ticker"] = ticker
        frame["lot"] = 10
        frame["sector"] = "energy"
        frame["share_type"] = "common"
        close = frame["close"].astype(float)
        frame["log_return"] = np.log(close / close.shift(1)).astype("float64")
        parts.append(frame)
    frame = pd.concat(parts, ignore_index=True)
    frame["volume"] = frame["volume"].astype("int64")
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return PanelFrame.build(frame)


def _share(ticker: str) -> SimpleNamespace:
    return SimpleNamespace(
        ticker=ticker,
        figi=f"FIGI_{ticker}",
        name=f"Name {ticker}",
        class_code="TQBR",
        currency="rub",
        country_of_risk="RU",
        lot=10,
        sector="energy",
        share_type=ShareType.SHARE_TYPE_COMMON,
        issue_size=1_000,
        nominal=SimpleNamespace(units=1, nano=0),
        div_yield_flag=False,
        liquidity_flag=True,
        short_enabled_flag=True,
        ipo_date=pd.Timestamp("2010-01-01", tz="UTC").to_pydatetime(),
        otc_flag=False,
        blocked_tca_flag=False,
        for_qual_investor_flag=False,
        api_trade_available_flag=True,
        buy_available_flag=True,
        sell_available_flag=True,
    )


class FakeApi:
    def __init__(self, shares: list[SimpleNamespace]) -> None:
        instruments = SimpleNamespace(
            shares=lambda instrument_status: SimpleNamespace(instruments=list(shares))
        )
        self.instruments = instruments

    def __enter__(self) -> "FakeApi":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class Store:
    """Fake ClickHouse layer plus the event log of one ``build_sample``."""

    def __init__(self, *, shares: tuple[str, ...] = INCLUDED) -> None:
        self.shares = [_share(ticker) for ticker in shares]
        self.events: list[str] = []
        self.bulk_reads: list[list[str]] = []
        self.bulk_frames: dict[str, CandleFrame] = {
            ticker: _candles(seed=index) for index, ticker in enumerate(INCLUDED)
        }
        self.catalog = _catalog()
        self.panel = _panel()
        self.market = equal_weight_market(self.panel)
        self.ingest_results: dict[str, Any] = {}
        self.ingest_errors: list[str] = []
        self.publish_artifacts: list[dict[str, Any]] | None = None
        self.publish_calls = 0
        self.published = False
        self.counts = {"panel": 7, "market": 3}
        self.today_calls = 0
        self.dropped_rows = 0
        self.reset_calls = 0
        self.bulk_error: Exception | None = None
        self.frames_for_panel: dict[str, CandleFrame] | None = None

    # --- ClickHouse layer
    def ensure_schema(self, client: Any) -> list[str]:
        del client
        return []

    def read_candles_bulk(
        self,
        client: Any,
        tickers: list[str],
        *,
        class_code: str,
        start: Any = None,
        end: Any = None,
    ):
        del client, class_code, start, end
        self.events.append("read_candles_bulk")
        self.bulk_reads.append([str(ticker) for ticker in tickers])
        if self.bulk_error is not None:
            raise self.bulk_error
        frames = self.bulk_frames
        if self.frames_for_panel is not None and len(self.bulk_reads) > 1:
            frames = self.frames_for_panel
        return {
            ticker: frames.get(ticker, _candles())
            for ticker in (str(item) for item in tickers)
        }

    def ingest(self, client: Any, token: str, **kwargs: Any):
        del client, token
        ticker = str(kwargs["ticker"])
        result = self.ingest_results.get(ticker)
        if result is not None:
            return result
        if ticker in self.ingest_errors:
            return SimpleNamespace(
                ticker=ticker,
                mode="topup",
                n_fetched=0,
                n_total=100,
                window_start=None,
                window_end=None,
                error="network blip",
            )
        return SimpleNamespace(
            ticker=ticker,
            mode="topup",
            n_fetched=2,
            n_total=302,
            window_start=None,
            window_end=None,
            error=None,
        )

    def publish_catalog(self, client: Any, catalog: UniverseFrame, **kwargs: Any):
        del client, kwargs
        self.events.append("publish_catalog")
        # The read-back sees exactly what was published.
        self.catalog = catalog
        self.published_catalog = catalog
        return [{"kind": "clickhouse", "table": "universe_catalog", "rows": len(catalog)}]

    def read_catalog(self, client: Any, *, catalog_id: str | None = None):
        del client, catalog_id
        return self.catalog

    def write_dropped_returns(self, client: Any, sample_id: str, dropped: pd.DataFrame) -> int:
        del client, sample_id
        self.events.append("write_dropped_returns")
        self.dropped_rows = len(dropped)
        return len(dropped)

    def publish_sample(self, bundle: SampleBundle, **kwargs: Any) -> list[dict[str, Any]]:
        del kwargs
        self.events.append("publish_sample")
        self.publish_calls += 1
        if self.publish_artifacts is not None:
            return self.publish_artifacts
        if bundle.panel.empty:
            return []
        self.published = True
        return [
            {"kind": "clickhouse", "table": "panel_daily", "rows": len(bundle.panel)},
            {"kind": "clickhouse", "table": "sample_publications", "rows": 1},
        ]

    def is_published(self, sample_id: str, *, client: Any) -> bool:
        del sample_id, client
        self.events.append("is_published")
        return self.published

    def count_rows(self, *, sample_id: str, client: Any) -> dict[str, int]:
        del sample_id, client
        return dict(self.counts)

    def read_panel(self, *, sample_id: str, client: Any) -> PanelFrame:
        del sample_id, client
        self.events.append("read_panel")
        return self.panel

    def read_market(self, *, sample_id: str, client: Any) -> MarketFrame:
        del sample_id, client
        self.events.append("read_market")
        return self.market

    def reset_client(self) -> None:
        self.reset_calls += 1


@pytest.fixture()
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    state = Store()
    monkeypatch.setattr(service_module, "ensure_schema", state.ensure_schema)
    monkeypatch.setattr(service_module, "ingest_ticker", state.ingest)
    monkeypatch.setattr(service_module, "read_candles_bulk", state.read_candles_bulk)
    monkeypatch.setattr(service_module, "publish_catalog", state.publish_catalog)
    monkeypatch.setattr(service_module, "read_catalog", state.read_catalog)
    monkeypatch.setattr(service_module, "write_dropped_returns", state.write_dropped_returns)
    monkeypatch.setattr(service_module, "publish_sample", state.publish_sample)
    monkeypatch.setattr(service_module, "is_published", state.is_published)
    monkeypatch.setattr(service_module, "count_rows", state.count_rows)
    monkeypatch.setattr(service_module, "read_panel", state.read_panel)
    monkeypatch.setattr(service_module, "read_market", state.read_market)
    monkeypatch.setattr(service_module, "reset_client", state.reset_client)
    monkeypatch.setattr(service_module, "Client", lambda token: FakeApi(state.shares))
    monkeypatch.setattr(service_module, "moscow_today", _counted_today(state))
    monkeypatch.setattr(
        service_module,
        "clickhouse_settings",
        lambda: SimpleNamespace(host="localhost"),
    )
    return state


def _counted_today(state: Store):
    def today() -> date:
        state.today_calls += 1
        return TODAY

    return today


def _key(**kwargs: Any) -> SampleKey:
    parameters = {
        "as_of": TODAY,
        "min_bars": MIN_BARS,
        "return_jump": 0.5,
        "refresh": False,
        "tickers": INCLUDED,
        "start": date(2023, 1, 1),
        "end": TODAY,
    }
    parameters.update(kwargs)
    return SampleKey(**parameters)


def _build(store: Store, **kwargs: Any) -> SampleBundle:
    return MarketService(client_factory=lambda: object()).build_sample("token", _key(**kwargs))


# ----------------------------------------------------------------------
# tests


def test_disabled_store_raises_with_a_readable_text(monkeypatch) -> None:
    monkeypatch.setattr(service_module, "clickhouse_settings", lambda: None)

    with pytest.raises(ClickHouseDisabled, match="TINVEST_CLICKHOUSE_HOST"):
        MarketService().build_sample("token", _key())


def test_today_is_computed_exactly_once(store: Store) -> None:
    _build(store)
    assert store.today_calls == 1


def test_the_panel_is_read_in_one_batched_query(store: Store) -> None:
    _build(store)

    # Phase 1 (catalog) and phase 2 (panel): one query each, never per ticker.
    assert store.bulk_reads == [list(INCLUDED), list(INCLUDED)]


def test_dropped_returns_are_written_before_the_registry(store: Store) -> None:
    _build(store)

    assert store.events.index("write_dropped_returns") < store.events.index(
        "publish_sample"
    )


def test_the_frames_are_replaced_by_the_read_back(store: Store) -> None:
    bundle = _build(store)

    assert store.events[-2:] == ["read_panel", "read_market"]
    assert bundle.panel is store.panel
    assert bundle.market is store.market
    assert bundle.sample_id is not None
    assert bundle.sample_id.startswith("sha256:")


def test_artifacts_carry_both_the_catalog_and_the_sample(store: Store) -> None:
    bundle = _build(store)

    tables = [artifact["table"] for artifact in bundle.artifacts or []]
    assert tables == ["universe_catalog", "panel_daily", "sample_publications"]


def test_an_already_published_sample_is_reported_as_reused(store: Store) -> None:
    store.publish_artifacts = []
    store.published = True

    bundle = _build(store)

    sample_artifacts = (bundle.artifacts or [])[1:]
    assert [artifact["status"] for artifact in sample_artifacts] == [
        "reused",
        "reused",
        "reused",
    ]
    assert [artifact["rows"] for artifact in sample_artifacts] == [7, 3, 1]
    assert "read_panel" in store.events


def test_an_empty_panel_is_not_published_and_not_read_back(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    store.bulk_frames = {}
    store.frames_for_panel = {}

    bundle = _build(store, min_bars=10_000)

    assert bundle.panel.empty
    assert bundle.market.empty
    assert "read_panel" not in store.events
    assert [artifact["table"] for artifact in bundle.artifacts or []] == ["universe_catalog"]
    assert "не включён ни один тикер" in caplog.text


def test_a_non_empty_catalog_without_included_tickers_warns(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    store.bulk_frames = {"AAA": _candles(rows=10), "BBB": _candles(rows=10)}

    _build(store)

    assert "проверьте min_bars и полноту истории" in caplog.text


def test_a_degraded_top_up_keeps_the_ticker_and_warns(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    store.ingest_errors = ["AAA"]

    bundle = _build(store)

    assert "накопленную историю" in caplog.text
    assert set(bundle.universe["ticker"]) == set(INCLUDED)
    assert bool(bundle.universe.loc[bundle.universe["ticker"] == "AAA", "included"].iloc[0])


def test_a_ticker_without_data_is_excluded_with_fetch_error(store: Store) -> None:
    store.ingest_errors = ["AAA"]
    store.ingest_results["AAA"] = SimpleNamespace(
        ticker="AAA",
        mode="initial",
        n_fetched=0,
        n_total=0,
        window_start=None,
        window_end=None,
        error="api is down",
    )

    _build(store)

    catalog = store.published_catalog
    row = catalog.loc[catalog["ticker"] == "AAA"].iloc[0]
    assert not bool(row["included"])
    assert row["exclude_reason"] == "fetch_error"


def test_a_requested_ticker_missing_from_the_api_warns(
    store: Store, caplog: pytest.LogCaptureFixture
) -> None:
    _build(store, tickers=("AAA", "ZZZ"))

    assert "отсутствуют в каталоге TQBR" in caplog.text
    assert "ZZZ" in caplog.text


def test_an_unavailable_store_resets_the_client(store: Store) -> None:
    store.bulk_error = ClickHouseUnavailable("ClickHouse is unreachable")

    with pytest.raises(ClickHouseUnavailable):
        _build(store)
    assert store.reset_calls == 1


def test_build_sample_writes_no_market_files(store: Store, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    _build(store)

    # A1: the working path never creates ``data/processed``.
    assert not (tmp_path / "data" / "processed").exists()
    assert not (tmp_path / "data").exists()
