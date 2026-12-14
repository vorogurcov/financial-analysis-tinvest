"""Runner period warnings, PNG-only saving, statuses and demo chart export."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import dataclasses

import numpy as np
import pandas as pd
import pytest

from tinvest.execution import runner as runner_module
from tinvest.execution.model import SampleBundle, SampleKey
from tinvest.execution.sample import SampleBundle as ReExportedBundle
from tinvest.research.panel import MarketFrame, PanelFrame, equal_weight_market
from tinvest.research.universe import UniverseFrame


def _panel(n_days: int = 300, tickers: tuple[str, ...] = ("AAA", "BBB", "CCC")) -> PanelFrame:
    times = pd.bdate_range("2023-01-02", periods=n_days, tz="UTC")
    rng = np.random.default_rng(42)
    parts = []
    for index, ticker in enumerate(tickers):
        noise = rng.normal(0.0002 * (index + 1), 0.01, size=n_days)
        close = 100.0 * np.exp(np.cumsum(noise))
        log_return = np.concatenate(([np.nan], np.diff(np.log(close))))
        parts.append(
            pd.DataFrame(
                {
                    "ticker": ticker,
                    "time": times,
                    "open": close,
                    "high": close * 1.01,
                    "low": close * 0.99,
                    "close": close,
                    "volume": np.full(n_days, 1000 + index * 100, dtype=np.int64),
                    "lot": np.full(n_days, 10, dtype=np.int64),
                    "sector": "energy" if index == 0 else f"sector_{index // 5}",
                    "share_type": "common",
                    "log_return": log_return,
                }
            )
        )
    frame = pd.concat(parts, ignore_index=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return PanelFrame.build(frame)


def _universe(tickers: tuple[str, ...] = ("AAA", "BBB", "CCC")) -> UniverseFrame:
    rows = []
    for ticker in tickers:
        rows.append(
            {
                "ticker": ticker,
                "figi": f"FIGI_{ticker}",
                "name": ticker,
                "class_code": "TQBR",
                "currency": "rub",
                "country_of_risk": "RU",
                "lot": 10,
                "sector": "energy",
                "share_type": "common",
                "issue_size": 1000,
                "nominal": 1.0,
                "div_yield_flag": False,
                "liquidity_flag": True,
                "short_enabled_flag": True,
                "ipo_date": pd.Timestamp("2010-01-01", tz="UTC"),
                "included": True,
                "exclude_reason": "",
            }
        )
    frame = pd.DataFrame(rows)
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def _bundle(n_days: int = 300) -> SampleBundle:
    panel = _panel(n_days)
    return SampleBundle(
        key=SampleKey(
            as_of=date(2024, 1, 1),
            min_bars=0,
            return_jump=0.5,
            refresh=False,
            tickers=("AAA", "BBB", "CCC"),
            start=date(2023, 1, 2),
            end=date(2024, 3, 1),
        ),
        universe=_universe(),
        panel=panel,
        market=equal_weight_market(panel),
    )


class FakeCache:
    def __init__(self, bundle: SampleBundle) -> None:
        self.bundle = bundle

    def get_or_build(self, token: str, key: SampleKey) -> SampleBundle:
        del token
        return dataclasses.replace(self.bundle, key=key)


def test_saving_writes_only_png_and_emits_artifact(tmp_path: Path, monkeypatch) -> None:
    out_dir = tmp_path / "run"
    seen: list[dict] = []
    result = runner_module._run_volume(
        bundle=_bundle(),
        params={"min_rows": 10},
        results_dir=out_dir,
        on_artifact=seen.append,
    )
    names = sorted(path.name for path in out_dir.iterdir())
    assert names
    assert all(name.endswith(".png") for name in names)
    assert not any(path.suffix in {".csv", ".txt", ".json"} for path in out_dir.iterdir())
    assert result["artifacts"]
    artifact = result["artifacts"][-1]
    assert artifact["kind"] == "real_charts"
    assert artifact["status"] == "written"
    assert artifact["path"] == str(out_dir)
    assert artifact["files"] == names
    assert artifact["n_files"] == len(names)
    assert seen and seen[-1]["status"] == "written"
    assert "Не удалось" not in (result["message"] or "")


def test_no_results_dir_does_not_call_plot(tmp_path: Path, monkeypatch) -> None:
    called = {"plot": 0}

    def fake_plot(self):
        called["plot"] += 1
        return None

    monkeypatch.setattr(runner_module.VolumeImpact, "plot", fake_plot)
    result = runner_module._run_volume(bundle=_bundle(), params={"min_rows": 10})
    assert called["plot"] == 0
    assert "artifacts" not in result
    assert not list(tmp_path.iterdir())


def test_plot_error_is_error_artifact_with_warning(tmp_path: Path, monkeypatch) -> None:
    def boom(self):
        raise RuntimeError("violin failed")

    monkeypatch.setattr(runner_module.VolumeImpact, "plot", boom)
    out_dir = tmp_path / "err"
    result = runner_module._run_volume(
        bundle=_bundle(), params={"min_rows": 10}, results_dir=out_dir
    )
    artifact = result["artifacts"][-1]
    assert artifact["status"] == "error"
    assert artifact["files"] == []
    assert "violin failed" in artifact["error"]
    assert "Не удалось создать графики" in (result["message"] or "")
    assert not out_dir.exists()


def test_partial_plot_keeps_actual_files(tmp_path: Path, monkeypatch) -> None:
    def partial_plot(self):
        path = Path(self.config.figure_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial-png")
        raise RuntimeError("second figure failed")

    monkeypatch.setattr(runner_module.VolumeImpact, "plot", partial_plot)
    out_dir = tmp_path / "partial"
    result = runner_module._run_volume(
        bundle=_bundle(), params={"min_rows": 10}, results_dir=out_dir
    )
    artifact = result["artifacts"][-1]
    assert artifact["status"] == "partial"
    assert artifact["files"] == ["task2_abs_return_vs_volume.png"]
    assert "second figure failed" in artifact["error"]
    assert "Не удалось создать все графики" in (result["message"] or "")
    assert out_dir.is_dir()


def test_empty_plot_creates_no_folder_and_warns(tmp_path: Path) -> None:
    # min_rows huge -> no volume models -> plot draws nothing and saves nothing.
    out_dir = tmp_path / "empty"
    result = runner_module._run_volume(
        bundle=_bundle(), params={"min_rows": 100000}, results_dir=out_dir
    )
    artifact = result["artifacts"][-1]
    assert artifact["status"] == "empty"
    assert artifact["files"] == []
    assert not out_dir.exists()
    assert "Графики не построены" in (result["message"] or "")


def test_vol_forecast_does_not_write_csv_into_results(tmp_path: Path) -> None:
    out_dir = tmp_path / "forecast"
    result = runner_module._run_vol_forecast(
        bundle=_bundle(n_days=120),
        params={"min_market_days": 400},
        results_dir=out_dir,
    )
    artifact = result["artifacts"][-1]
    assert artifact["status"] == "empty"
    assert not out_dir.exists()
    assert "Прогноз пропущен" in (result["message"] or "")
    assert "Графики не построены" in (result["message"] or "")


def test_distribution_without_figures_dir_does_not_fail() -> None:
    result = runner_module._run_distribution(bundle=_bundle(n_days=60), params={})
    assert result["summary"]["n_tickers"] == 3
    assert result["charts"]


def test_short_period_and_lowered_min_bars_warn(monkeypatch) -> None:
    bundle = _bundle(n_days=5)
    monkeypatch.setattr(runner_module, "sample_cache", FakeCache(bundle))
    result = runner_module.run_experiment(
        experiment="volume",
        token="t",
        params={"min_rows": 1},
        sample={
            "start_date": "2024-01-01",
            "end_date": "2024-01-10",
            "min_bars": 100,
        },
    )
    message = result["message"] or ""
    assert "Период слишком короткий" in message
    assert "Не хватает" in message and "нед." in message
    assert "Порог min_bars снижен до 100" in message
    assert result["sample_meta"]["period"] == {
        "start": "2024-01-01",
        "end": "2024-01-10",
    }


def test_empty_panel_error_has_period_hint(monkeypatch) -> None:
    bundle = _bundle(n_days=5)
    bundle.panel = PanelFrame.blank()
    bundle.market = MarketFrame.blank()
    monkeypatch.setattr(runner_module, "sample_cache", FakeCache(bundle))
    with pytest.raises(ValueError) as excinfo:
        runner_module.run_experiment(
            experiment="volume",
            token="t",
            params={},
            sample={
                "start_date": "2024-01-01",
                "end_date": "2024-01-10",
                "min_bars": 252,
                "portfolio": {"id": "p", "name": "test", "tickers": ["AAA"]},
            },
        )
    message = str(excinfo.value)
    assert "нет данных ни по одному тикеру" in message
    assert "Не хватает" in message and "min_bars" in message
