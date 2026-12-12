"""Execution: the portfolio snapshot, its sample key, the cache and the catalog."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tinvest.execution import runner as runner_module
from tinvest.execution import sample as sample_module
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
            lookback_days=0,
            min_bars=0,
            return_jump=0.5,
            refresh=False,
            tickers=panel_tickers,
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


def _install_builders(monkeypatch, panel: PanelFrame | None = None) -> dict[str, object]:
    state: dict[str, object] = {"builds": 0, "loaded_universes": []}
    sample_panel = panel or _panel(("AAA", "BBB"))
    catalog = _universe([_card("AAA", included=True), _card("BBB", included=True)])

    def fake_build(token, config, *, root=None):
        del token, config, root
        state["builds"] = int(state["builds"]) + 1
        return catalog

    def fake_load(root, *, return_jump=0.5, universe=None):
        del root, return_jump
        state["loaded_universes"].append(universe)  # type: ignore[union-attr]
        return sample_panel

    monkeypatch.setattr(sample_module, "build_universe", fake_build)
    monkeypatch.setattr(sample_module, "load_panel", fake_load)
    monkeypatch.setattr(sample_module, "equal_weight_market", lambda frame: MarketFrame.blank())
    return state


def _key(index: int, *, refresh: bool = False) -> SampleKey:
    return SampleKey(
        lookback_days=100 + index,
        min_bars=10,
        return_jump=0.5,
        refresh=refresh,
        tickers=(f"T{index}",),
    )


def test_cache_reuses_an_identical_key(monkeypatch) -> None:
    state = _install_builders(monkeypatch)
    cache = SampleCache()
    first = cache.get_or_build("token", _key(0))
    second = cache.get_or_build("token", _key(0))
    assert first is second
    assert state["builds"] == 1


def test_cache_keeps_two_portfolios_apart(monkeypatch) -> None:
    state = _install_builders(monkeypatch)
    cache = SampleCache()
    cache.get_or_build("token", _key(0))
    cache.get_or_build("token", _key(1))
    assert state["builds"] == 2


def test_cache_evicts_the_oldest_of_three(monkeypatch) -> None:
    state = _install_builders(monkeypatch)
    cache = SampleCache()
    for index in range(3):
        cache.get_or_build("token", _key(index))
    # The first key is still in the LRU.
    cache.get_or_build("token", _key(0))
    assert state["builds"] == 3
    cache.get_or_build("token", _key(3))
    cache.get_or_build("token", _key(1))  # evicted by key 3
    assert state["builds"] == 5


def test_refresh_always_rebuilds(monkeypatch) -> None:
    state = _install_builders(monkeypatch)
    cache = SampleCache()
    cache.get_or_build("token", _key(0))
    cache.get_or_build("token", _key(0, refresh=True))
    assert state["builds"] == 2
    # The refreshed bundle is cached under refresh=False.
    cache.get_or_build("token", _key(0))
    assert state["builds"] == 2


def test_panel_is_built_from_the_freshly_built_catalog(monkeypatch) -> None:
    state = _install_builders(monkeypatch)
    cache = SampleCache()
    bundle = cache.get_or_build("token", _key(0))
    loaded = state["loaded_universes"]
    assert loaded and loaded[0] is bundle.universe


# ----------------------------------------------------------------------
# distribution catalog


def test_distribution_reads_the_sample_catalog_not_the_file(monkeypatch) -> None:
    seen: dict[str, object] = {}

    class FakeDistribution:
        def __init__(self, config) -> None:
            seen["config"] = config
            seen["tickers"] = sorted(pd.read_parquet(config.universe_path)["ticker"])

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
    # The catalog was a private temporary file, cleaned up with the run.
    assert isinstance(config.universe_path, Path)
    assert not config.universe_path.exists()
    assert result["summary"] == {"n_tickers": 2}
