"""Execute one experiment and return summary + chart series.

This module is intentionally HTTP-agnostic: the FastAPI layer, the TUI and
future machine interfaces (for example an MCP server) all call
``run_experiment`` directly and share the same implementation.
"""

from __future__ import annotations

import os

# Must be set before analytics modules import pyplot: the worker thread has no
# display and every figure is saved straight to a PNG file.
os.environ.setdefault("MPLBACKEND", "Agg")

from collections.abc import Callable
from dataclasses import asdict
import logging
from pathlib import Path
from typing import Any

import pandas as pd

from tinvest.analytics.correlation import CorrelationConfig, ReturnCorrelation
from tinvest.analytics.distribution import DistributionConfig, ReturnDistribution
from tinvest.analytics.hypotheses import HypothesisConfig, ReturnHypotheses
from tinvest.analytics.vol_forecast import VolForecastConfig, VolatilityForecast
from tinvest.analytics.volume import VolumeConfig, VolumeImpact
from tinvest.charts.spec import charts_to_dicts
from tinvest.common.cancel import CancelToken, cancel_scope, check_cancel
from tinvest.execution.figures import (
    append_message,
    chart_artifact,
    chart_warning,
    figure_files,
    remove_empty_dir,
    save_analysis_figures,
)
from tinvest.execution.model import SampleBundle, SampleKey, sample_meta
from tinvest.execution.period import (
    RECOMMENDED_MIN_BARS,
    estimate_trading_days,
    resolve_period,
    short_period_hint,
)
from tinvest.execution.sample import sample_cache
from tinvest.execution.summaries import summary_to_dict
from tinvest.portfolios.models import portfolio_from_sample
from tinvest.research.universe import moscow_today

logger = logging.getLogger(__name__)


def run_experiment(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any] | None,
    on_phase: Callable[[str], None] | None = None,
    cancel: CancelToken | None = None,
    on_sample: Callable[[SampleBundle], None] | None = None,
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute one experiment inside a cancellation scope.

    ``on_sample`` is an optional hook that receives the built sample before any
    analytics run. ``on_artifact`` receives the ``real_charts`` artifact as soon
    as the PNG folder is known, and ``results_dir`` enables saving real
    Matplotlib figures there (only PNG files are ever written).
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
            on_artifact=on_artifact,
            results_dir=results_dir,
        )


def _execute(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any],
    on_phase: Callable[[str], None] | None,
    on_sample: Callable[[SampleBundle], None] | None = None,
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    portfolio = portfolio_from_sample(sample)
    today = moscow_today()
    start, end = resolve_period(sample, today=today)
    min_bars = int(sample.get("min_bars", 252))
    key = SampleKey(
        as_of=today,
        min_bars=min_bars,
        return_jump=float(sample.get("return_jump", 0.5)),
        refresh=bool(sample.get("refresh", False)),
        tickers=tuple(sorted(portfolio["tickers"])),
        start=start,
        end=end,
    )
    check_cancel()
    if on_phase is not None:
        on_phase("preparing_sample")
    # The network call itself is not interruptible; the next checkpoint after
    # it is where a cancelled run stops.
    bundle = sample_cache.get_or_build(token, key)
    check_cancel()
    if bundle.panel.empty:
        message = f"Портфель «{portfolio['name']}»: нет данных ни по одному тикеру"
        days = estimate_trading_days(start, end)
        hint = short_period_hint(start, end, min_bars=key.min_bars, available_bars=days)
        if hint:
            message += f". {hint}"
        message += f". Проверьте min_bars (сейчас {key.min_bars}) или увеличьте период."
        raise ValueError(message)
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
    result = runner(
        bundle=bundle,
        params=params,
        on_artifact=on_artifact,
        results_dir=Path(results_dir) if results_dir is not None else None,
    )
    check_cancel()
    meta = result.setdefault("sample_meta", sample_meta(bundle))
    _annotate_portfolio_meta(result, meta, bundle, portfolio)
    _append_period_warnings(result, bundle, key, start, end)
    return result


def _append_period_warnings(
    result: dict[str, Any],
    bundle: SampleBundle,
    key: SampleKey,
    start: Any,
    end: Any,
) -> None:
    panel = pd.DataFrame(bundle.panel)
    n_bars = int(panel["time"].nunique()) if not panel.empty and "time" in panel else 0
    notes: list[str] = []
    if n_bars < RECOMMENDED_MIN_BARS:
        warning = (
            f"Период слишком короткий ({n_bars} торговых баров при рекомендуемом "
            f"минимуме {RECOMMENDED_MIN_BARS}): результаты могут быть менее надёжными."
        )
        hint = short_period_hint(
            start,
            end,
            min_bars=max(RECOMMENDED_MIN_BARS, key.min_bars),
            available_bars=n_bars,
        )
        if hint:
            warning = f"{warning} {hint}"
        notes.append(warning)
    if key.min_bars < RECOMMENDED_MIN_BARS:
        notes.append(
            f"Порог min_bars снижен до {key.min_bars} (рекомендуемый минимум "
            f"{RECOMMENDED_MIN_BARS}): результаты могут быть менее надёжными."
        )
    if notes:
        append_message(result, " ".join(notes))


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


# ----------------------------------------------------------------------
# figure saving


def _emit_artifact(
    result: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None,
    artifact: dict[str, Any],
) -> None:
    payload = dict(artifact)
    if on_artifact is not None:
        on_artifact(dict(payload))
    result.setdefault("artifacts", []).append(payload)


def _save_figures(
    analysis: Any,
    result: dict[str, Any],
    results_dir: Path | None,
    on_artifact: Callable[[dict[str, Any]], None] | None,
) -> bool:
    """Save ``analysis.plot()`` PNGs and emit the ``real_charts`` artifact."""
    if results_dir is None:
        return False
    out_dir = Path(results_dir)
    error_text: str | None = None
    try:
        files = save_analysis_figures(analysis, out_dir)
    except Exception as exc:  # noqa: BLE001 — run stays DONE with a warning
        logger.exception("Failed to create real charts in %s", out_dir)
        error_text = str(exc) or exc.__class__.__name__
        files = figure_files(out_dir)
        if not files:
            remove_empty_dir(out_dir)
        status = "partial" if files else "error"
    else:
        status = "written" if files else "empty"
    warning = chart_warning(status, n_files=len(files), error=error_text)
    if warning:
        append_message(result, warning)
    artifact = chart_artifact(out_dir, status=status, files=files, error=error_text)
    _emit_artifact(result, on_artifact, artifact)
    return True


def _png(results_dir: Path | None, name: str) -> Path | None:
    return Path(results_dir) / name if results_dir is not None else None


def _run_distribution(
    *,
    bundle: SampleBundle,
    params: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    del params
    # The metrics need the catalog of *this* sample, and it is handed over
    # in memory: no market file is read or written by the working path.
    analysis = ReturnDistribution(
        DistributionConfig(
            figures_dir=Path(results_dir) if results_dir is not None else None,
            universe=bundle.universe,
        )
    )
    analysis.prepare(bundle.panel)
    analysis.analyze()
    result = {
        "summary": summary_to_dict(analysis.get_summary()),
        "charts": charts_to_dicts(analysis.chart_specs()),
        "message": None,
    }
    _save_figures(analysis, result, results_dir, on_artifact)
    return result


def _run_volume(
    *,
    bundle: SampleBundle,
    params: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    analysis = VolumeImpact(
        VolumeConfig(
            horizon=int(params.get("horizon", 5)),
            volume_window=int(params.get("volume_window", 21)),
            min_rows=int(params.get("min_rows", 100)),
            figure_path=_png(results_dir, "task2_abs_return_vs_volume.png"),
            lead_vol_figure_path=_png(results_dir, "task2_lead_vol.png"),
            coefficients_figure_path=_png(results_dir, "task2_coefficients.png"),
        )
    )
    analysis.prepare(bundle.panel)
    analysis.analyze()
    summary = analysis.get_summary()
    charts = analysis.chart_specs()
    message = None if summary.n_tickers else "Модели объёма не оценены: недостаточно строк."
    result = {
        "summary": summary_to_dict(summary),
        "charts": charts_to_dicts(charts),
        "message": message,
    }
    _save_figures(analysis, result, results_dir, on_artifact)
    return result


def _compare_ticker(params: dict[str, Any]) -> str | None:
    if not bool(params.get("compare")):
        return None
    raw = params.get("ticker")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _run_correlation(
    *,
    bundle: SampleBundle,
    params: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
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
            heatmap_path=_png(results_dir, "task3_corr_heatmap.png"),
            rolling_path=_png(results_dir, "task3_rolling_corr.png"),
            regimes_path=_png(results_dir, "task3_regime_bars.png"),
            compare_scatter_path=_png(results_dir, "task3_compare_scatter.png"),
            compare_cumulative_path=_png(results_dir, "task3_compare_cumulative.png"),
            compare_rolling_path=_png(results_dir, "task3_compare_rolling.png"),
        )
    )
    analysis.prepare(bundle.panel, bundle.market)
    analysis.analyze()
    result = {
        "summary": summary_to_dict(analysis.get_summary()),
        "charts": charts_to_dicts(analysis.chart_specs()),
        "message": analysis.reliability_note,
    }
    _save_figures(analysis, result, results_dir, on_artifact)
    return result


def _run_hypotheses(
    *,
    bundle: SampleBundle,
    params: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    analysis = ReturnHypotheses(
        HypothesisConfig(
            ljung_lags=int(params.get("ljung_lags", 10)),
            arch_lags=int(params.get("arch_lags", 5)),
            rv_window=int(params.get("rv_window", 21)),
            hac_lags=int(params.get("hac_lags", 21)),
            min_returns=int(params.get("min_returns", 200)),
            min_tickers=int(params.get("min_tickers", 15)),
            alpha=float(params.get("alpha", 0.05)),
            acf_path=_png(results_dir, "task4_acf.png"),
            reject_share_path=_png(results_dir, "task4_reject_share.png"),
            weekday_path=_png(results_dir, "task4_weekday.png"),
        )
    )
    analysis.prepare(bundle.panel)
    analysis.analyze()
    summaries = analysis.get_summary()
    result = {
        "summary": [asdict(item) for item in summaries],
        "charts": charts_to_dicts(analysis.chart_specs()),
        "message": analysis.reliability_note,
    }
    _save_figures(analysis, result, results_dir, on_artifact)
    return result


def _run_vol_forecast(
    *,
    bundle: SampleBundle,
    params: dict[str, Any],
    on_artifact: Callable[[dict[str, Any]], None] | None = None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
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
            # Never let analyze() write CSV/txt into the PNG-only folder.
            output_dir=None,
            roc_path=_png(results_dir, "task5_roc.png"),
            importance_path=_png(results_dir, "task5_importance.png"),
            calibration_path=_png(results_dir, "task5_calibration.png"),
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
    result = {
        "summary": summary_to_dict(summary),
        "charts": charts_to_dicts(charts),
        "message": message,
    }
    _save_figures(analysis, result, results_dir, on_artifact)
    return result
