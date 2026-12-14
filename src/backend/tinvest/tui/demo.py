"""Deterministic synthetic runs for ``tinvest-tui --demo`` and tests.

The demo never touches the network, the token or the candle cache. It is useful
for onboarding and for exercising the renderers on a machine without data.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
import time
from typing import Any

from tinvest.common.cancel import CancelToken
from tinvest.execution.figures import (
    append_message,
    chart_artifact,
    chart_warning,
    figure_files,
    remove_empty_dir,
)
from tinvest.execution.period import resolve_period
from tinvest.portfolios.models import portfolio_from_sample

logger = logging.getLogger(__name__)


def demo_run_experiment(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any] | None,
    on_phase=None,
    cancel: CancelToken | None = None,
    on_artifact=None,
    results_dir: Path | None = None,
) -> dict[str, Any]:
    del token, params
    if cancel is not None:
        cancel.check()
    if on_phase is not None:
        on_phase("preparing_sample")
    logger.info("Demo: preparing synthetic sample")
    _sleep(0.15, cancel)
    if on_phase is not None:
        on_phase("running")
    logger.info("Demo: running %s", experiment)
    _sleep(0.15, cancel)
    # The portfolio comes from the same resolver the live runner uses, so a
    # demo run shows the composition the next live run would use.
    portfolio = portfolio_from_sample(sample or {})
    n_tickers = len(portfolio["tickers"])
    payload = _payload(experiment)
    if cancel is not None:
        cancel.check()
    summary = payload.get("summary")
    if isinstance(summary, dict) and "n_tickers" in summary:
        payload["summary"] = {**summary, "n_tickers": n_tickers}
    period = None
    try:
        start, end = resolve_period(sample or {})
        period = {"start": start.isoformat(), "end": end.isoformat()}
    except ValueError:
        period = None
    payload["sample_meta"] = {
        "fingerprint": "sha256:demo",
        "n_tickers": n_tickers,
        "n_rows": n_tickers * 720,
        "start": "2023-01-03T00:00:00+00:00",
        "end": "2025-12-01T00:00:00+00:00",
        "period": period,
        "portfolio": portfolio,
        "missing_tickers": [],
        "excluded": {},
    }
    if results_dir is not None:
        _save_demo_charts(payload, Path(results_dir), on_artifact, cancel)
    return payload


def _save_demo_charts(
    payload: dict[str, Any],
    out_dir: Path,
    on_artifact,
    cancel: CancelToken | None,
) -> None:
    error_text: str | None = None
    try:
        # Lazy import: --demo without saving must not import matplotlib.
        from tinvest.charts.export import export_charts

        files = export_charts(list(payload.get("charts") or []), out_dir)
    except Exception as exc:  # noqa: BLE001 — run stays DONE with a warning
        logger.exception("Demo: failed to export charts to %s", out_dir)
        error_text = str(exc) or exc.__class__.__name__
        files = figure_files(out_dir)
        if not files:
            remove_empty_dir(out_dir)
        status = "partial" if files else "error"
    else:
        status = "written" if files else "empty"
    if cancel is not None:
        cancel.check()
    warning = chart_warning(status, n_files=len(files), error=error_text)
    if warning:
        append_message(payload, warning)
    artifact = chart_artifact(out_dir, status=status, files=files, error=error_text)
    if on_artifact is not None:
        on_artifact(dict(artifact))
    payload.setdefault("artifacts", []).append(dict(artifact))


def _sleep(seconds: float, cancel: CancelToken | None) -> None:
    """Sleep in small steps so cancellation is felt during the demo run."""
    deadline = time.monotonic() + seconds
    while True:
        if cancel is not None:
            cancel.check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.05, remaining))


def _payload(experiment: str) -> dict[str, Any]:
    builders = {
        "distribution": _distribution,
        "volume": _volume,
        "correlation": _correlation,
        "hypotheses": _hypotheses,
        "vol_forecast": _vol_forecast,
    }
    builder = builders.get(experiment, _distribution)
    return builder()


def _distribution() -> dict[str, Any]:
    centers = [round(-3.0 + index * 0.25, 2) for index in range(25)]
    bins = [
        {
            "x0": center - 0.125,
            "x1": center + 0.125,
            "density": math.exp(-(center**2) / 0.6) + 0.02,
        }
        for center in centers
    ]
    qq_panels = [
        {
            "id": f"qq_{ticker}",
            "title": ticker,
            "kind": "scatter",
            "series": [
                {
                    "name": ticker,
                    "x": [-2.5, -1.5, -0.5, 0.5, 1.5, 2.5],
                    "values": [-2.8, -1.6, -0.4, 0.6, 1.7, 3.0],
                }
            ],
        }
        for ticker in ("SBER", "GAZP", "LKOH", "ROSN")
    ]
    return {
        "summary": {
            "n_tickers": 48,
            "median_ann_vol": 0.312,
            "highest_vol_sector_group": "IT",
            "base_r_squared": 0.281,
            "jarque_bera_reject_share": 0.917,
        },
        "charts": [
            {
                "id": "return_hist",
                "title": "Стандартизованные дневные лог-доходности",
                "kind": "histogram",
                "x_label": "Стандартизованная доходность",
                "y_label": "Плотность",
                "bins": bins,
                "reference_line": [{"x": -2, "y": 0.05}, {"x": 0, "y": 0.4}, {"x": 2, "y": 0.05}],
            },
            {"id": "qq_grid", "title": "QQ-графики", "kind": "qq_grid", "panels": qq_panels},
            {
                "id": "vol_by_sector",
                "title": "Годовая волатильность по секторам",
                "kind": "boxplot",
                "boxes": [
                    {"label": "Energy", "min": 0.12, "q1": 0.21, "median": 0.29, "q3": 0.38, "max": 0.61},
                    {"label": "Finance", "min": 0.10, "q1": 0.18, "median": 0.25, "q3": 0.33, "max": 0.55},
                    {"label": "IT", "min": 0.18, "q1": 0.30, "median": 0.42, "q3": 0.58, "max": 0.91},
                ],
            },
            {
                "id": "vol_vs_size",
                "title": "Волатильность и размер выпуска",
                "kind": "scatter",
                "x_label": "ln(размер выпуска)",
                "y_label": "Годовая волатильность",
                "series": [
                    {
                        "name": "Energy",
                        "x": [18.1, 19.4, 20.2, 21.0, 22.3],
                        "values": [0.22, 0.18, 0.25, 0.31, 0.28],
                    },
                    {
                        "name": "IT",
                        "x": [17.2, 18.0, 18.9, 19.8],
                        "values": [0.41, 0.36, 0.49, 0.55],
                    },
                ],
            },
        ],
        "message": None,
    }


def _volume() -> dict[str, Any]:
    deciles = list(range(1, 11))
    means = [0.004 + index * 0.0012 for index in range(10)]
    return {
        "summary": {
            "n_tickers": 46,
            "coef_a": 0.0041,
            "p_value_a": 0.0001,
            "coef_b": 0.0032,
            "p_value_b": 0.0004,
            "coef_c": 0.0027,
            "p_value_c": 0.0018,
            "spearman_median": 0.18,
            "spearman_positive_share": 0.74,
        },
        "charts": [
            {
                "id": "abs_return_vs_volume",
                "title": "Средний |r| по децилям аномального оборота",
                "kind": "errorbar",
                "x": deciles,
                "x_label": "дециль",
                "y_label": "Средний |r|",
                "series": [
                    {
                        "name": "Средний |r|",
                        "values": means,
                        "yerr_low": [0.0004] * 10,
                        "yerr_high": [0.0005] * 10,
                    }
                ],
            },
            {
                "id": "lead_vol",
                "title": "Будущая волатильность по децилям оборота",
                "kind": "errorbar",
                "x": deciles,
                "series": [
                    {
                        "name": "future_rv_5",
                        "values": [0.012 + index * 0.002 for index in range(10)],
                        "yerr_low": [0.0008] * 10,
                        "yerr_high": [0.0010] * 10,
                    }
                ],
            },
            {
                "id": "coefficients",
                "title": "Коэффициенты abn_volume",
                "kind": "errorbar",
                "x": ["A", "B", "C", "A_trim", "B_trim"],
                "series": [
                    {
                        "name": "abn_volume",
                        "values": [0.0041, 0.0032, 0.0027, 0.0039, 0.0030],
                        "yerr_low": [0.0006] * 5,
                        "yerr_high": [0.0006] * 5,
                    }
                ],
            },
        ],
        "message": None,
    }


def _correlation() -> dict[str, Any]:
    labels = ["Energy | GAZP", "Energy | LKOH", "Finance | SBER", "IT | YDEX"]
    matrix = [
        [1.0, 0.72, 0.41, 0.18],
        [0.72, 1.0, 0.38, 0.22],
        [0.41, 0.38, 1.0, 0.31],
        [0.18, 0.22, 0.31, 1.0],
    ]
    rolling = [round(0.32 + 0.1 * math.sin(index / 8), 3) for index in range(40)]
    market_rv = [round(0.18 + 0.05 * math.cos(index / 6), 3) for index in range(40)]
    return {
        "summary": {
            "mean_pair_corr": 0.41,
            "coef_b": 1.84,
            "p_value_b": 0.003,
            "mean_pair_corr_low_vol": 0.31,
            "mean_pair_corr_high_vol": 0.54,
            "n_pairs": 1128,
            "compare": {"alpha": 0.0002, "beta": 0.92, "pearson": 0.61, "r_squared": 0.37, "resid_vol": 0.014},
        },
        "charts": [
            {
                "id": "heatmap",
                "title": "Попарная корреляция Пирсона",
                "kind": "heatmap",
                "matrix": matrix,
                "x_labels": labels,
                "y_labels": labels,
            },
            {
                "id": "rolling",
                "title": "Скользящая корреляция и волатильность рынка",
                "kind": "dual_line",
                "x": [f"2025-{month:02d}-01" for month in range(1, 13)] * 3 + ["2025-12-01"] * 4,
                "x_label": "Дата",
                "y_label": "pair_corr",
                "y_label_right": "market_rv",
                "series": [
                    {"name": "pair_corr", "axis": "left", "values": rolling},
                    {"name": "market_rv", "axis": "right", "values": market_rv},
                ],
            },
            {
                "id": "regimes",
                "title": "Корреляция по терцилям рыночной RV",
                "kind": "bar",
                "categories": ["Низкая RV", "Средняя RV", "Высокая RV"],
                "values": [0.31, 0.46, 0.54],
                "y_label": "Средняя pair_corr",
            },
            {
                "id": "compare_scatter",
                "title": "Доходности SBER и рынка",
                "kind": "scatter",
                "series": [
                    {
                        "name": "SBER",
                        "x": [-0.03, -0.02, -0.01, 0.0, 0.01, 0.02, 0.03],
                        "values": [-0.028, -0.017, -0.012, 0.001, 0.009, 0.021, 0.027],
                    }
                ],
            },
        ],
        "message": None,
    }


def _hypotheses() -> dict[str, Any]:
    return {
        "summary": [
            {"test": "Ljung–Box (returns)", "share_rejected": 0.21, "p_median": 0.18},
            {"test": "Ljung–Box (squares)", "share_rejected": 0.88, "p_median": 0.001},
            {"test": "ARCH-LM", "share_rejected": 0.91, "p_median": 0.0004},
            {"test": "Weekday", "share_rejected": 0.06, "p_median": 0.61},
            {"test": "RV persistence", "share_rejected": 0.97, "p_median": 0.0001},
        ],
        "charts": [
            {
                "id": "acf",
                "title": "Медианная АКФ доходностей и квадратов",
                "kind": "line",
                "x": list(range(1, 11)),
                "x_label": "Лаг",
                "y_label": "АКФ",
                "series": [
                    {"name": "Доходности", "values": [0.05, 0.02, -0.01, 0.03, 0.0, -0.02, 0.01, 0.02, -0.01, 0.0]},
                    {"name": "Квадраты", "values": [0.31, 0.27, 0.24, 0.21, 0.18, 0.16, 0.14, 0.12, 0.11, 0.09]},
                ],
            },
            {
                "id": "reject_share",
                "title": "Доли отклонений гипотез до и после Холма",
                "kind": "grouped_bar",
                "categories": ["lb_return", "lb_square", "arch_lm", "weekday", "rv_persist"],
                "groups": [
                    {"name": "Сырая доля", "values": [0.21, 0.88, 0.91, 0.06, 0.97]},
                    {"name": "После Холма", "values": [0.12, 0.81, 0.86, 0.01, 0.95]},
                ],
            },
            {
                "id": "weekday",
                "title": "Модуль доходности по дням недели",
                "kind": "boxplot",
                "boxes": [
                    {"label": "Пн", "min": 0.2, "q1": 0.5, "median": 0.8, "q3": 1.2, "max": 3.1},
                    {"label": "Ср", "min": 0.2, "q1": 0.5, "median": 0.8, "q3": 1.1, "max": 2.8},
                    {"label": "Пт", "min": 0.2, "q1": 0.5, "median": 0.9, "q3": 1.3, "max": 3.4},
                ],
            },
        ],
        "message": None,
    }


def _vol_forecast() -> dict[str, Any]:
    fpr = [index / 20 for index in range(21)]
    return {
        "summary": {
            "gate_passed": True,
            "hgb_beats_baseline": True,
            "auc_rv_21": 0.61,
            "auc_logit": 0.66,
            "auc_hgb": 0.71,
            "n_tickers": 44,
        },
        "charts": [
            {
                "id": "roc",
                "title": "ROC: прогноз повышенной волатильности",
                "kind": "line",
                "x_label": "FPR",
                "y_label": "TPR",
                "series": [
                    {"name": "диагональ", "x": [0.0, 1.0], "values": [0.0, 1.0]},
                    {"name": "rv_21 AUC=0.610", "x": fpr, "values": [min(1.0, value * 1.4) for value in fpr]},
                    {"name": "hgb AUC=0.710", "x": fpr, "values": [min(1.0, value**0.6) for value in fpr]},
                ],
            },
            {
                "id": "importance",
                "title": "Перестановочная важность HGB",
                "kind": "bar",
                "categories": ["rv_21", "market_rv", "log_return", "volume", "sector"],
                "values": [0.061, 0.042, 0.018, 0.009, 0.003],
                "y_label": "Падение ROC-AUC",
                "horizontal": True,
            },
            {
                "id": "calibration",
                "title": "Калибровка HGB",
                "kind": "line",
                "x_label": "Предсказанная вероятность",
                "y_label": "Доля положительных",
                "series": [
                    {"name": "идеал", "x": [0.0, 1.0], "values": [0.0, 1.0]},
                    {
                        "name": "HGB",
                        "x": [0.1, 0.3, 0.5, 0.7, 0.9],
                        "values": [0.08, 0.27, 0.46, 0.66, 0.87],
                    },
                ],
            },
        ],
        "message": None,
    }
