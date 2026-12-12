"""The universe is built for exactly one portfolio: fill, skip, warn."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from tinvest.client.frames import CandleFrame
from tinvest.research import universe as universe_module
from tinvest.research.config import ResearchConfig
from tinvest.research.panel import load_panel
from tinvest.research.universe import UniverseFrame, build_universe, universe_path
from tinvest.storage import candles_dir, write_candles


def _trading_days(n: int) -> pd.DatetimeIndex:
    return pd.bdate_range(start=datetime(2020, 1, 2, tzinfo=timezone.utc), periods=n, tz="UTC")


def _candles(n: int = 300, *, seed: int = 0) -> CandleFrame:
    rng = np.random.default_rng(seed)
    times = _trading_days(n)
    close = np.exp(np.log(100.0) + np.cumsum(rng.normal(0.0, 0.01, size=n)))
    frame = pd.DataFrame(
        {
            "time": times,
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.full(n, 1000, dtype=np.int64),
        }
    )
    return CandleFrame.build(frame)


def _card(ticker: str) -> dict[str, object]:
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
        "included": False,
        "exclude_reason": "",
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


def _install_client(monkeypatch, tickers: list[str]) -> None:
    shares = [SimpleNamespace(ticker=ticker) for ticker in tickers]

    class FakeClient:
        def __init__(self, token: str) -> None:
            self.token = token

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *exc_info) -> bool:
            return False

        @property
        def instruments(self) -> "FakeClient":
            return self

        def shares(self, **kwargs) -> SimpleNamespace:
            return SimpleNamespace(instruments=shares)

    monkeypatch.setattr(universe_module, "Client", FakeClient)
    monkeypatch.setattr(universe_module, "passes_card_filter", lambda share: True)
    monkeypatch.setattr(universe_module, "card_row", lambda share: _card(str(share.ticker)))


def _write_candles(root: Path, ticker: str, n: int = 300, *, seed: int = 0) -> None:
    write_candles(_candles(n, seed=seed), candles_dir(root, ticker))


def test_build_universe_keeps_only_the_portfolio(tmp_path: Path, monkeypatch) -> None:
    _install_client(monkeypatch, ["AAA", "BBB", "CCC"])
    for ticker in ("AAA", "BBB", "CCC"):
        _write_candles(tmp_path, ticker)

    config = ResearchConfig(tickers=("aaa", "BBB"))
    catalog = build_universe("token", config, root=tmp_path)

    frame = pd.DataFrame(catalog)
    assert sorted(frame["ticker"]) == ["AAA", "BBB"]
    assert frame["included"].all()
    assert set(frame["exclude_reason"]) == {""}
    # The on-disk catalog is the portfolio catalog too.
    assert sorted(pd.read_parquet(universe_path(tmp_path))["ticker"]) == ["AAA", "BBB"]


def test_candles_are_fetched_only_for_portfolio_tickers(tmp_path: Path, monkeypatch) -> None:
    _install_client(monkeypatch, ["AAA", "BBB", "CCC"])
    for ticker in ("AAA", "BBB", "CCC"):
        _write_candles(tmp_path, ticker)

    fetched: list[str] = []
    original = universe_module._load_or_fetch_candles

    def spy(token, *, ticker, **kwargs):
        fetched.append(ticker)
        return original(token, ticker=ticker, **kwargs)

    monkeypatch.setattr(universe_module, "_load_or_fetch_candles", spy)
    build_universe("token", ResearchConfig(tickers=("AAA", "CCC")), root=tmp_path)
    assert sorted(fetched) == ["AAA", "CCC"]


def test_missing_tickers_warn_but_do_not_fail(tmp_path: Path, monkeypatch, caplog) -> None:
    _install_client(monkeypatch, ["AAA"])
    _write_candles(tmp_path, "AAA")
    with caplog.at_level("WARNING", logger="tinvest.research.universe"):
        catalog = build_universe("token", ResearchConfig(tickers=("AAA", "ZZZ")), root=tmp_path)
    assert sorted(pd.DataFrame(catalog)["ticker"]) == ["AAA"]
    assert any("ZZZ" in record.message for record in caplog.records)


def test_short_history_is_excluded_without_a_cap(tmp_path: Path, monkeypatch) -> None:
    _install_client(monkeypatch, ["AAA", "BBB", "CCC"])
    _write_candles(tmp_path, "AAA", 300)
    _write_candles(tmp_path, "BBB", 300)
    _write_candles(tmp_path, "CCC", 10)
    catalog = build_universe(
        "token", ResearchConfig(tickers=("AAA", "BBB", "CCC")), root=tmp_path
    )
    frame = pd.DataFrame(catalog).set_index("ticker")
    assert frame.loc["AAA", "included"]
    assert frame.loc["BBB", "included"]
    assert not frame.loc["CCC", "included"]
    assert frame.loc["CCC", "exclude_reason"] == "too_few_bars"
    assert "over_cap" not in set(frame["exclude_reason"])


def test_research_config_requires_a_non_empty_portfolio() -> None:
    with pytest.raises(ValueError):
        ResearchConfig(tickers=())
    with pytest.raises(ValueError):
        ResearchConfig(tickers=("SBER SBER",))


def test_research_config_normalizes_tickers() -> None:
    config = ResearchConfig(tickers=(" sber ", "SBER", "gazp"))
    assert config.tickers == ("SBER", "GAZP")


def test_load_panel_uses_the_given_catalog(tmp_path: Path) -> None:
    _write_candles(tmp_path, "AAA")
    _write_candles(tmp_path, "BBB")
    catalog = _universe(
        [
            {**_card("AAA"), "included": True, "exclude_reason": ""},
            {**_card("BBB"), "included": False, "exclude_reason": "too_few_bars"},
        ]
    )
    # Poison the on-disk catalog: it says the opposite of the argument.
    path = universe_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _universe(
        [
            {**_card("AAA"), "included": False, "exclude_reason": "too_few_bars"},
            {**_card("BBB"), "included": True, "exclude_reason": ""},
        ]
    ).to_parquet(path, index=False)

    panel = load_panel(tmp_path, universe=catalog)
    assert set(pd.DataFrame(panel)["ticker"]) == {"AAA"}

    from_file = load_panel(tmp_path)
    assert set(pd.DataFrame(from_file)["ticker"]) == {"BBB"}
