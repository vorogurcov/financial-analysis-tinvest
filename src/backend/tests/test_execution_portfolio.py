"""Execution: the portfolio snapshot, its sample key, the cache and the catalog."""

from __future__ import annotations

from datetime import date, datetime, timezone
import threading

import numpy as np
import pandas as pd
import pytest

from tinvest.execution import runner as runner_module
from tinvest.execution.sample import SampleBundle, SampleCache, SampleKey
from tinvest.portfolios.models import DEFAULT_PORTFOLIO_TICKERS, portfolio_from_sample
from tinvest.research.panel import MarketFrame, PanelFrame, equal_weight_market
from tinvest.research.universe import UniverseFrame


def _trading_days(n: int) -> pd.DatetimeIndex:
    return pd.bdate_range(start=datetime(2020, 1, 2, tzinfo=timezone.utc), periods=n, tz="UTC")


def _panel(tickers: tuple[str, ...], n_days: int = 12) -> PanelFrame:
    times = _trading_days(n_days)
    parts: list[pd.DataFrame] = []
    for offset, ticker in enumerate(tickers):
        close = 100.0 + offset + np.arange(n_days, dtype=float)
        rng = np.random.default_rng(offset)
        log_return = rng.normal(0.0, 0.01, size=n_days)
        log_return[0] = np.nan
        parts.append(
            pd.DataFrame(
                {
                    "ticker": ticker,
                    "time": times,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": np.full(n_days, 1000, dtype=np.int64),
                    "lot": np.full(n_days, 1, dtype=np.int64),
                    "sector": "energy",
                    "share_type": "common",
                    "log_return": log_return,
                }
            )
        )
    frame = pd.concat(parts, ignore_index=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return PanelFrame.build(frame)


def _card(ticker: str, *, included: bool, reason: str = "") -> dict[str, object]:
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
        "exclude_reason": reason,
    }


def _universe(rows: list[dict[str, object]]) -> UniverseFrame:
    frame = pd.DataFrame(rows)
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def _bundle(
    *,
    panel_tickers: tuple[str, ...] = ("AAA", "BBB"),
    universe_rows: list[dict[str, object]] | None = None,
    n_days: int = 12,
) -> SampleBundle:
    panel = _panel(panel_tickers, n_days)
    market: MarketFrame = equal_weight_market(panel)
    rows = universe_rows or [
        _card(ticker, included=True) for ticker in panel_tickers
    ]
    return SampleBundle(
        key=SampleKey(
            as_of=date(2024, 1, 1),
            min_bars=0,
            return_jump=0.5,
            refresh=False,
            tickers=panel_tickers,
            start=date(2024, 1, 1),
            end=date(2024, 1, 31),
        ),
        universe=_universe(rows),
        panel=panel,
        market=market,
    )


class RecordingCache:
    def __init__(self, bundle: SampleBundle) -> None:
        self.bundle = bundle
        self.keys: list[SampleKey] = []

    def get_or_build(self, token: str, key: SampleKey) -> SampleBundle:
        del token
        self.keys.append(key)
        return self.bundle


def _execute(monkeypatch, *, sample, bundle=None, experiment="volume", params=None):
    cache = RecordingCache(bundle or _bundle())
    monkeypatch.setattr(runner_module, "sample_cache", cache)
    result = runner_module.run_experiment(
        experiment=experiment,
        token="token",
        params=params or {"min_rows": 1},
        sample=sample,
    )
    return cache, result


# ----------------------------------------------------------------------
# sample key


def test_run_without_portfolio_uses_the_default(monkeypatch) -> None:
    cache, _result = _execute(monkeypatch, sample={})
    assert cache.keys[-1].tickers == tuple(sorted(DEFAULT_PORTFOLIO_TICKERS))


def test_run_uses_the_requested_portfolio(monkeypatch) -> None:
    sample = {
        "portfolio": {"id": "custom", "name": "мой", "tickers": ["GAZP", "sber"]},
    }
    cache, _result = _execute(monkeypatch, sample=sample)
    assert cache.keys[-1].tickers == ("GAZP", "SBER")


def test_run_rejects_an_empty_portfolio(monkeypatch) -> None:
    sample = {"portfolio": {"id": "x", "name": "x", "tickers": []}}
    with pytest.raises(ValueError):
        _execute(monkeypatch, sample=sample)


def test_run_rejects_a_broken_portfolio(monkeypatch) -> None:
    sample = {"portfolio": ["SBER"]}
    with pytest.raises(ValueError):
        _execute(monkeypatch, sample=sample)


def test_portfolio_from_sample_contract() -> None:
    assert portfolio_from_sample({})["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)
    assert portfolio_from_sample({"portfolio": {"tickers": ["gazp"]}}) == {
        "id": "custom",
        "name": "custom",
        "tickers": ["GAZP"],
    }
    with pytest.raises(ValueError):
        portfolio_from_sample({"portfolio": {"tickers": []}})


# ----------------------------------------------------------------------
# sample meta


def test_sample_meta_keeps_the_requested_portfolio_and_the_gaps(monkeypatch) -> None:
    portfolio = {
        "id": "p1",
        "name": "мой",
        "tickers": ["AAA", "BBB", "CCC"],
    }
    bundle = _bundle(
        panel_tickers=("AAA", "BBB"),
        universe_rows=[
            _card("AAA", included=True),
            _card("BBB", included=False, reason="too_few_bars"),
        ],
    )
    _cache, result = _execute(monkeypatch, sample={"portfolio": portfolio}, bundle=bundle)
    meta = result["sample_meta"]
    assert meta["portfolio"] == portfolio
    assert meta["missing_tickers"] == ["CCC"]
    assert meta["excluded"] == {"BBB": "too_few_bars"}
    assert "CCC" in (result["message"] or "")
    assert meta["n_tickers"] == 2


def test_empty_panel_fails_with_the_portfolio_name(monkeypatch) -> None:
    bundle = _bundle()
    bundle.panel = PanelFrame.blank()
    bundle.market = MarketFrame.blank()
    with pytest.raises(ValueError, match="пустой"):
        _execute(
            monkeypatch,
            sample={"portfolio": {"id": "p", "name": "пустой", "tickers": ["AAA"]}},
            bundle=bundle,
        )


# ----------------------------------------------------------------------
# cache


class FakeMarketService:
    """Stand-in for ``MarketService`` behind the cache's DI seam."""

    def __init__(self, bundle: SampleBundle | None = None) -> None:
        self.bundle = bundle or _bundle()
        self.builds = 0
        self.keys: list[SampleKey] = []
        self.returned: list[SampleBundle] = []

    def build_sample(self, token: str, key: SampleKey) -> SampleBundle:
        del token
        self.builds += 1
        self.keys.append(key)
        bundle = SampleBundle(
            key=key,
            universe=self.bundle.universe,
            panel=self.bundle.panel,
            market=self.bundle.market,
        )
        self.returned.append(bundle)
        return bundle


def _install_service(
    bundle: SampleBundle | None = None,
) -> tuple[FakeMarketService, SampleCache]:
    service = FakeMarketService(bundle)
    return service, SampleCache(service=service)


def _key(
    index: int,
    *,
    refresh: bool = False,
    as_of: date = date(2024, 1, 1),
    min_bars: int = 10,
) -> SampleKey:
    return SampleKey(
        as_of=as_of,
        min_bars=min_bars,
        return_jump=0.5,
        refresh=refresh,
        tickers=(f"T{index}",),
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
    )


def test_cache_reuses_an_identical_key() -> None:
    service, cache = _install_service()
    first = cache.get_or_build("token", _key(0))
    second = cache.get_or_build("token", _key(0))
    assert first is second
    assert service.builds == 1


def test_cache_keeps_two_portfolios_apart() -> None:
    service, cache = _install_service()
    cache.get_or_build("token", _key(0))
    cache.get_or_build("token", _key(1))
    assert service.builds == 2


def test_cache_evicts_the_oldest_of_three() -> None:
    service, cache = _install_service()
    for index in range(3):
        cache.get_or_build("token", _key(index))
    # The first key is still in the LRU.
    cache.get_or_build("token", _key(0))
    assert service.builds == 3
    cache.get_or_build("token", _key(3))
    cache.get_or_build("token", _key(1))  # evicted by key 3
    assert service.builds == 5


def test_refresh_always_rebuilds() -> None:
    service, cache = _install_service()
    cache.get_or_build("token", _key(0))
    refreshed = cache.get_or_build("token", _key(0, refresh=True))
    assert service.builds == 2
    # The refreshed bundle is cached under refresh=False and never claims to be
    # a refresh.
    assert refreshed.key.refresh is False
    cache.get_or_build("token", _key(0))
    assert service.builds == 2


def test_daily_rollover_is_a_cache_miss() -> None:
    service, cache = _install_service()
    cache.get_or_build("token", _key(0, as_of=date(2024, 1, 1)))
    cache.get_or_build("token", _key(0, as_of=date(2024, 1, 2)))
    assert service.builds == 2
    # The same day is still a hit.
    cache.get_or_build("token", _key(0, as_of=date(2024, 1, 2)))
    assert service.builds == 2


def test_a_changed_min_bars_rebuilds() -> None:
    service, cache = _install_service()
    cache.get_or_build("token", _key(0, min_bars=252))
    cache.get_or_build("token", _key(0, min_bars=100))
    assert service.builds == 2


def test_the_bundle_comes_from_the_service() -> None:
    bundle = _bundle(panel_tickers=("AAA", "BBB"))
    service, cache = _install_service(bundle)
    built = cache.get_or_build("token", _key(0))
    assert built in service.returned
    assert built.universe is bundle.universe
    assert built.panel is bundle.panel


class BlockingService(FakeMarketService):
    """Block the ``SLOW`` ticker until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def build_sample(self, token: str, key: SampleKey) -> SampleBundle:
        if key.tickers == ("SLOW",):
            self.entered.set()
            assert self.release.wait(timeout=5.0)
        return super().build_sample(token, key)


def test_builds_run_outside_the_cache_lock() -> None:
    service = BlockingService()
    cache = SampleCache(service=service)
    slow = SampleKey(
        as_of=date(2024, 1, 1),
        min_bars=10,
        return_jump=0.5,
        refresh=False,
        tickers=("SLOW",),
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
    )
    errors: list[BaseException] = []

    def run_slow() -> None:
        try:
            cache.get_or_build("token", slow)
        except BaseException as exc:  # noqa: BLE001 — surfaced in the assertion
            errors.append(exc)

    worker = threading.Thread(target=run_slow)
    worker.start()
    assert service.entered.wait(timeout=5.0)
    try:
        # A different key must not wait for the in-flight build.
        fast = cache.get_or_build("token", _key(1))
        assert fast.key.tickers == ("T1",)
        # Only the fast build has completed; the slow one is still in flight.
        assert service.builds == 1
    finally:
        service.release.set()
        worker.join(timeout=5.0)
    assert errors == []
    assert service.builds == 2


# ----------------------------------------------------------------------
# distribution catalog


def test_distribution_reads_the_sample_catalog_not_the_file(monkeypatch) -> None:
    seen: dict[str, object] = {}

    class FakeDistribution:
        def __init__(self, config) -> None:
            seen["config"] = config
            seen["tickers"] = sorted(pd.DataFrame(config.universe)["ticker"])

        def prepare(self, panel, market=None):
            return panel

        def analyze(self) -> None:
            return None

        def get_summary(self) -> dict[str, object]:
            return {"n_tickers": len(seen["tickers"])}

        def chart_specs(self) -> list:
            return []

    monkeypatch.setattr(runner_module, "ReturnDistribution", FakeDistribution)
    bundle = _bundle(
        panel_tickers=("AAA", "BBB"),
        universe_rows=[
            _card("AAA", included=True),
            _card("BBB", included=True),
        ],
    )
    result = runner_module._run_distribution(bundle=bundle, params={})
    assert seen["tickers"] == ["AAA", "BBB"]
    config = seen["config"]
    # The catalog is handed over in memory: no temporary parquet exists any more.
    assert config.universe is bundle.universe
    assert result["summary"] == {"n_tickers": 2}
