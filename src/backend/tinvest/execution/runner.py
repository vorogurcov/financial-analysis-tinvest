"""Execute one experiment and return summary + chart series.

This module is intentionally HTTP-agnostic: the FastAPI layer, the TUI and
future machine interfaces (for example an MCP server) all call
``run_experiment`` directly and share the same implementation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
import hashlib
from pathlib import Path
import tempfile
from typing import Any

import pandas as pd

from tinvest.analytics.correlation import CorrelationConfig, ReturnCorrelation
from tinvest.analytics.distribution import DistributionConfig, ReturnDistribution
from tinvest.analytics.hypotheses import HypothesisConfig, ReturnHypotheses
from tinvest.analytics.vol_forecast import VolForecastConfig, VolatilityForecast
from tinvest.analytics.volume import VolumeConfig, VolumeImpact
from tinvest.charts.spec import charts_to_dicts
from tinvest.common.cancel import CancelToken, cancel_scope, check_cancel
from tinvest.execution.sample import SampleBundle, SampleKey, sample_cache
from tinvest.execution.summaries import summary_to_dict
from tinvest.portfolios.models import portfolio_from_sample


def run_experiment(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any] | None,
    on_phase: Callable[[str], None] | None = None,
    cancel: CancelToken | None = None,
    on_sample: Callable[[SampleBundle], None] | None = None,
) -> dict[str, Any]:
    """Execute one experiment inside a cancellation scope.

    ``on_sample`` is an optional hook that receives the built sample before any
    analytics run. The runner itself knows nothing about storage: the API and
    the TUI pass a ClickHouse publisher through it.
    """
    if sample is None:
        raise ValueError("sample parameters are required")
    with cancel_scope(cancel):
        return _execute(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            on_phase=on_phase,
            on_sample=on_sample,
        )


def _execute(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any],
    on_phase: Callable[[str], None] | None,
    on_sample: Callable[[SampleBundle], None] | None = None,
) -> dict[str, Any]:
    portfolio = portfolio_from_sample(sample)
    key = SampleKey(
        lookback_days=int(sample.get("lookback_days", 1095)),
        min_bars=int(sample.get("min_bars", 252)),
        return_jump=float(sample.get("return_jump", 0.5)),
        refresh=bool(sample.get("refresh", False)),
        tickers=tuple(sorted(portfolio["tickers"])),
    )
    check_cancel()
    if on_phase is not None:
        on_phase("preparing_sample")
    # The network call itself is not interruptible; the next checkpoint after
    # it is where a cancelled run stops.
    bundle = sample_cache.get_or_build(token, key)
    check_cancel()
    if bundle.panel.empty:
        raise ValueError(f"Портфель «{portfolio['name']}»: нет данных ни по одному тикеру")
    if on_sample is not None:
        # Exactly once per run, before analytics. Exceptions propagate: the
        # caller's policy decides whether a publication failure is fatal.
        on_sample(bundle)
    if on_phase is not None:
        on_phase("running")

    runners = {
        "distribution": _run_distribution,
        "volume": _run_volume,
        "correlation": _run_correlation,
        "hypotheses": _run_hypotheses,
        "vol_forecast": _run_vol_forecast,
    }
    runner = runners.get(experiment)
    if runner is None:
        raise ValueError(f"Unknown experiment: {experiment}")
    result = runner(bundle=bundle, params=params)
    check_cancel()
    meta = result.setdefault("sample_meta", sample_meta(bundle))
    _annotate_portfolio_meta(result, meta, bundle, portfolio)
    return result


def _annotate_portfolio_meta(
    result: dict[str, Any],
    meta: dict[str, Any],
    bundle: SampleBundle,
    portfolio: dict[str, Any],
) -> None:
    """Attach the requested portfolio and what actually made it into the panel.

    ``portfolio`` is the request; ``missing_tickers`` are the names with no
    data at all, and ``excluded`` carries the universe reason for the requested
    names that were fetched but not included. This is a snapshot: renaming or
    deleting the portfolio later never rewrites a saved run.
    """
    meta["portfolio"] = portfolio
    actual = {str(value) for value in pd.DataFrame(bundle.panel)["ticker"].unique()}
    requested = set(portfolio["tickers"])
    meta["missing_tickers"] = sorted(requested - actual)
    universe = pd.DataFrame(bundle.universe)
    if universe.empty or "ticker" not in universe.columns:
        meta["excluded"] = {}
    else:
        excluded = universe.loc[
            (~universe["included"].astype(bool)) & universe["ticker"].astype(str).isin(requested)
        ]
        meta["excluded"] = {
            str(row.ticker): str(row.exclude_reason) for row in excluded.itertuples()
        }
    if meta["missing_tickers"]:
        note = f"Тикеры портфеля без данных: {', '.join(meta['missing_tickers'])}."
        result["message"] = f"{result['message']} {note}" if result.get("message") else note


def sample_meta(bundle: SampleBundle) -> dict[str, Any]:
    """Describe the sample that was actually used for the run.

    The fingerprint is a structural identity (tickers, date range, row count)
    rather than a hash of every return. It is cheap, stable across processes
    and good enough to warn when two runs were made on different samples.
    """
    panel = pd.DataFrame(bundle.panel)
    tickers = sorted(str(value) for value in panel["ticker"].unique())
    times = pd.to_datetime(panel["time"], utc=True, errors="coerce")
    start = times.min()
    end = times.max()
    digest = hashlib.sha256()
    digest.update("\n".join(tickers).encode("utf-8"))
    digest.update(
        f"|{start.isoformat() if pd.notna(start) else ''}"
        f"|{end.isoformat() if pd.notna(end) else ''}"
        f"|{len(panel)}".encode("utf-8")
    )
    return {
        "fingerprint": f"sha256:{digest.hexdigest()[:16]}",
        "n_tickers": len(tickers),
        "n_rows": int(len(panel)),
        "start": start.isoformat() if pd.notna(start) else None,
        "end": end.isoformat() if pd.notna(end) else None,
    }


def _run_distribution(*, bundle: SampleBundle, params: dict[str, Any]) -> dict[str, Any]:
    del params
    with tempfile.TemporaryDirectory() as tmp:
        figures = Path(tmp) / "figures"
        figures.mkdir(parents=True, exist_ok=True)
        # The metrics need the catalog of *this* sample. ``universe.parquet`` on
        # disk belongs to whichever portfolio was built last, so the sample
        # frame is handed over through a private temporary parquet instead.
        universe_file = Path(tmp) / "universe.parquet"
        bundle.universe.to_parquet(universe_file, index=False)
        analysis = ReturnDistribution(
            DistributionConfig(
                figures_dir=figures,
                universe_path=universe_file,
            )
        )
        analysis.prepare(bundle.panel)
        analysis.analyze()
        return {
            "summary": summary_to_dict(analysis.get_summary()),
            "charts": charts_to_dicts(analysis.chart_specs()),
            "message": None,
        }


def _run_volume(*, bundle: SampleBundle, params: dict[str, Any]) -> dict[str, Any]:
    analysis = VolumeImpact(
        VolumeConfig(
            horizon=int(params.get("horizon", 5)),
            volume_window=int(params.get("volume_window", 21)),
            min_rows=int(params.get("min_rows", 100)),
        )
    )
    analysis.prepare(bundle.panel)
    analysis.analyze()
    summary = analysis.get_summary()
    charts = analysis.chart_specs()
    message = None if summary.n_tickers else "Модели объёма не оценены: недостаточно строк."
    return {
        "summary": summary_to_dict(summary),
        "charts": charts_to_dicts(charts),
        "message": message,
    }


def _compare_ticker(params: dict[str, Any]) -> str | None:
    if not bool(params.get("compare")):
        return None
    raw = params.get("ticker")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _run_correlation(*, bundle: SampleBundle, params: dict[str, Any]) -> dict[str, Any]:
    analysis = ReturnCorrelation(
        CorrelationConfig(
            min_overlap=int(params.get("min_overlap", 60)),
            window=int(params.get("window", 63)),
            min_names_in_window=int(params.get("min_names_in_window", 20)),
            min_returns_in_window=int(params.get("min_returns_in_window", 50)),
            stress_threshold=float(params.get("stress_threshold", -0.02)),
            min_stress_days=int(params.get("min_stress_days", 15)),
            min_regression_rows=int(params.get("min_regression_rows", 100)),
            ticker=_compare_ticker(params),
        )
    )
    analysis.prepare(bundle.panel, bundle.market)
    analysis.analyze()
    return {
        "summary": summary_to_dict(analysis.get_summary()),
        "charts": charts_to_dicts(analysis.chart_specs()),
        "message": analysis.reliability_note,
    }


def _run_hypotheses(*, bundle: SampleBundle, params: dict[str, Any]) -> dict[str, Any]:
    analysis = ReturnHypotheses(
        HypothesisConfig(
            ljung_lags=int(params.get("ljung_lags", 10)),
            arch_lags=int(params.get("arch_lags", 5)),
            rv_window=int(params.get("rv_window", 21)),
            hac_lags=int(params.get("hac_lags", 21)),
            min_returns=int(params.get("min_returns", 200)),
            min_tickers=int(params.get("min_tickers", 15)),
            alpha=float(params.get("alpha", 0.05)),
        )
    )
    analysis.prepare(bundle.panel)
    analysis.analyze()
    summaries = analysis.get_summary()
    return {
        "summary": [asdict(item) for item in summaries],
        "charts": charts_to_dicts(analysis.chart_specs()),
        "message": analysis.reliability_note,
    }


def _run_vol_forecast(*, bundle: SampleBundle, params: dict[str, Any]) -> dict[str, Any]:
    analysis = VolatilityForecast(
        VolForecastConfig(
            horizon=int(params.get("horizon", 5)),
            quantile=float(params.get("quantile", 0.8)),
            min_past_labels=int(params.get("min_past_labels", 120)),
            train_fraction=float(params.get("train_fraction", 0.8)),
            min_tickers=int(params.get("min_tickers", 40)),
            min_market_days=int(params.get("min_market_days", 400)),
            max_null_return_share=float(params.get("max_null_return_share", 0.05)),
            min_median_labels=int(params.get("min_median_labels", 150)),
            min_test_dates=int(params.get("min_test_dates", 60)),
            auc_floor=float(params.get("auc_floor", 0.5)),
            auc_margin=float(params.get("auc_margin", 0.02)),
            random_state=int(params.get("random_state", 0)),
        )
    )
    analysis.prepare(bundle.panel, bundle.market)
    analysis.analyze()
    summary = analysis.get_summary()
    charts = analysis.chart_specs()
    message = None
    if not summary.gate_passed:
        message = "Прогноз пропущен: порог качества данных не пройден."
    elif summary.hgb_beats_baseline is False:
        message = "Модель не улучшает опору на уже наблюдаемую волатильность."
    note = analysis.reliability_note
    if note:
        message = f"{message} {note}" if message else note
    return {
        "summary": summary_to_dict(summary),
        "charts": charts_to_dicts(charts),
        "message": message,
    }
