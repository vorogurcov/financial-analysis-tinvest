"""Small-portfolio behaviour: experiments run with a warning, not a block."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tinvest.analytics.correlation import CorrelationConfig, ReturnCorrelation
from tinvest.analytics.hypotheses import HypothesisConfig, ReturnHypotheses
from tinvest.analytics.vol_forecast import VolForecastConfig, VolatilityForecast
from tinvest.execution.sample import SampleBundle, SampleKey
from tinvest.research.panel import MarketFrame, PanelFrame, equal_weight_market


def _trading_days(n: int) -> pd.DatetimeIndex:
    return pd.bdate_range(start=pd.Timestamp("2020-01-02", tz="UTC"), periods=n)


def _returns(n_tickers: int, n_days: int, *, seed: int = 0) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    out: dict[str, np.ndarray] = {}
    for index in range(n_tickers):
        values = rng.normal(0.0, 0.005 + 0.001 * index, size=n_days)
        values[0] = np.nan
        out[f"T{index:02d}"] = values
    return out


def _panel_from_returns(returns: dict[str, np.ndarray]) -> PanelFrame:
    n = len(next(iter(returns.values())))
    times = _trading_days(n)
    parts: list[pd.DataFrame] = []
    for ticker, log_return in returns.items():
        close = np.exp(np.nancumsum(np.nan_to_num(log_return, nan=0.0)) + np.log(100.0))
        parts.append(
            pd.DataFrame(
                {
                    "ticker": ticker,
                    "time": times,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": np.full(n, 1000, dtype=np.int64),
                    "lot": np.full(n, 1, dtype=np.int64),
                    "sector": f"sector_{int(ticker[1:]) // 5}",
                    "share_type": "common",
                    "log_return": np.asarray(log_return, dtype=float),
                }
            )
        )
    frame = pd.concat(parts, ignore_index=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return PanelFrame.build(frame)


def _panel(n_tickers: int, n_days: int, *, seed: int = 0) -> PanelFrame:
    return _panel_from_returns(_returns(n_tickers, n_days, seed=seed))


def _bundle(panel: PanelFrame) -> SampleBundle:
    return SampleBundle(
        key=SampleKey(as_of=date(2024, 1, 1), min_bars=0, return_jump=0.5, refresh=False, tickers=(), start=date(2020, 1, 2), end=date(2024, 1, 1)),
        universe=_universe(),
        panel=panel,
        market=equal_weight_market(panel),
    )


def _universe():
    from tinvest.research.universe import UniverseFrame

    return UniverseFrame.blank()


# ----------------------------------------------------------------------
# correlation


def _correlation(panel: PanelFrame) -> ReturnCorrelation:
    analysis = ReturnCorrelation(CorrelationConfig())
    analysis.prepare(panel, equal_weight_market(panel))
    return analysis


def test_correlation_warns_and_still_computes_on_fifteen_names(caplog) -> None:
    panel = _panel(15, 200)
    analysis = _correlation(panel)
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        analysis.analyze()
    assert analysis.reliability_note is not None
    assert "менее надёжными" in analysis.reliability_note
    assert any("Корреляции" in record.message for record in caplog.records)
    rolling = pd.DataFrame(analysis.get_results().rolling)
    assert not rolling.empty
    # The recommended 20 names are not available, so the window runs on 15.
    assert int(rolling["n_names"].max()) == 15
    assert rolling["pair_corr"].notna().any()


def test_correlation_is_silent_at_the_recommended_size(caplog) -> None:
    panel = _panel(25, 200)
    analysis = _correlation(panel)
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        analysis.analyze()
    assert analysis.reliability_note is None
    assert caplog.records == []
    rolling = pd.DataFrame(analysis.get_results().rolling)
    assert int(rolling["n_names"].max()) == 25


# ----------------------------------------------------------------------
# hypotheses


def _hypotheses(panel: PanelFrame) -> ReturnHypotheses:
    analysis = ReturnHypotheses(HypothesisConfig())
    analysis.prepare(panel)
    return analysis


def test_hypotheses_warn_and_still_correct_on_fourteen_names(caplog) -> None:
    panel = _panel(14, 260)
    analysis = _hypotheses(panel)
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        tables = analysis.analyze()
    assert analysis.reliability_note is not None
    assert "менее надёжными" in analysis.reliability_note
    assert any("Гипотезы" in record.message for record in caplog.records)
    summaries = analysis.get_summary()
    assert summaries
    # Holm and the reject share are computed on the actual 14 names.
    assert any(item.reject_share is not None for item in summaries)
    tests = pd.DataFrame(tables.tests)
    assert tests["p_holm"].notna().any()


def test_hypotheses_are_silent_at_the_recommended_size(caplog) -> None:
    panel = _panel(15, 260)
    analysis = _hypotheses(panel)
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        analysis.analyze()
    assert analysis.reliability_note is None
    assert caplog.records == []


# ----------------------------------------------------------------------
# volatility forecast


def test_vol_forecast_warns_but_still_passes_the_gate(tmp_path: Path, caplog) -> None:
    panel = _panel(15, 520, seed=3)
    market = equal_weight_market(panel)
    config = VolForecastConfig(output_dir=tmp_path)
    analysis = VolatilityForecast(config)
    analysis.prepare(panel, market)
    with caplog.at_level(logging.WARNING, logger="tinvest.analytics.reliability"):
        analysis.analyze()
    summary = analysis.get_summary()
    assert analysis.reliability_note is not None
    assert "менее надёжными" in analysis.reliability_note
    assert any("Прогноз волатильности" in record.message for record in caplog.records)
    assert summary.gate_passed is True
    assert summary.n_tickers == 15
    # The gate has five blocking checks now; n_tickers is reported, not blocking.
    gate = pd.read_csv(tmp_path / "task5_gate.csv")
    assert set(gate["check"]) == {
        "n_market_days",
        "null_return_share",
        "median_labels",
        "n_test_dates",
        "both_classes",
    }
    assert not (tmp_path / "task5_skipped.txt").exists()
    assert not pd.DataFrame(analysis.get_results().metrics).empty


# ----------------------------------------------------------------------
# runner-level messages


def test_correlation_run_message_carries_the_warning() -> None:
    from tinvest.execution.runner import _run_correlation

    result = _run_correlation(bundle=_bundle(_panel(15, 200)), params={})
    assert "менее надёжными" in (result["message"] or "")


def test_hypotheses_run_message_carries_the_warning() -> None:
    from tinvest.execution.runner import _run_hypotheses

    result = _run_hypotheses(bundle=_bundle(_panel(14, 260)), params={})
    assert "менее надёжными" in (result["message"] or "")


def test_vol_forecast_run_message_merges_the_warning(monkeypatch) -> None:
    from tinvest.execution import runner

    @dataclass
    class _Summary:
        gate_passed: bool
        hgb_beats_baseline: bool | None

    class _Stub:
        reliability_note = "Эксперимент «Прогноз волатильности»: результаты могут быть менее надёжными."

        def __init__(self, config) -> None:
            self.config = config

        def prepare(self, panel, market=None):
            return panel

        def analyze(self) -> None:
            return None

        def get_summary(self) -> _Summary:
            return _Summary(gate_passed=False, hgb_beats_baseline=None)

        def chart_specs(self) -> list:
            return []

    monkeypatch.setattr(runner, "VolatilityForecast", _Stub)
    result = runner._run_vol_forecast(bundle=_bundle(_panel(3, 10)), params={})
    assert "Прогноз пропущен" in (result["message"] or "")
    assert "менее надёжными" in (result["message"] or "")


def test_market_frame_is_not_empty() -> None:
    market: MarketFrame = equal_weight_market(_panel(5, 30))
    assert not pd.DataFrame(market).empty
