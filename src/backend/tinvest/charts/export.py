"""ChartSpec dicts → Matplotlib PNG files (all ten chart kinds).

Used by the synthetic demo runner (and available as a general fallback): the
real experiments draw their own plots, while demo payloads only carry
ChartSpec dictionaries. The exporter writes PNG files only — no CSV, metadata
or any other files — and skips unknown chart kinds with a log warning.
"""

from __future__ import annotations

import logging
from pathlib import Path
import re
from typing import Any

logger = logging.getLogger(__name__)

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9А-Яа-яЁё_-]+")


def _imports():
    import matplotlib.pyplot as plt
    import numpy as np

    return plt, np


def _safe_name(chart: dict[str, Any], index: int, used: set[str]) -> str:
    raw = str(chart.get("id") or chart.get("title") or f"chart_{index + 1}")
    cleaned = _SAFE_NAME_RE.sub("_", raw).strip("._-") or f"chart_{index + 1}"
    base = cleaned[:80]
    name = f"{base}.png"
    suffix = 2
    while name in used:
        name = f"{base}_{suffix}.png"
        suffix += 1
    used.add(name)
    return name


def _numeric(values: Any) -> list[float]:
    result: list[float] = []
    for value in values or []:
        if value is None or isinstance(value, bool):
            result.append(float("nan"))
            continue
        try:
            result.append(float(value))
        except (TypeError, ValueError):
            result.append(float("nan"))
    return result


def _plain_x(x: Any, length: int) -> list[Any]:
    if x is None:
        return list(range(length))
    values = list(x)
    if len(values) != length:
        values = values[:length]
    if len(values) < length:
        values = values + [None] * (length - len(values))
    return values


def _series_xy(series: dict[str, Any], chart: dict[str, Any]) -> tuple[list[Any], list[float]]:
    values = _numeric(series.get("values"))
    x = series.get("x") if series.get("x") is not None else chart.get("x")
    return _plain_x(x, len(values)), values


def _apply_labels(ax: Any, chart: dict[str, Any]) -> None:
    title = chart.get("title") or chart.get("id")
    if title:
        ax.set_title(str(title))
    if chart.get("x_label"):
        ax.set_xlabel(str(chart["x_label"]))
    if chart.get("y_label"):
        ax.set_ylabel(str(chart["y_label"]))
    ax.grid(True, alpha=0.3)


def _plot_line(ax: Any, chart: dict[str, Any], plt: Any, np: Any, *, dual: bool = False) -> Any:
    del plt, np
    series_list = list(chart.get("series") or [])
    right_ax = None
    left_labels: list[str] = []
    right_labels: list[str] = []
    for series in series_list:
        x, y = _series_xy(series, chart)
        axis_side = str(series.get("axis") or "left")
        target = ax
        if axis_side == "right":
            if right_ax is None:
                right_ax = ax.twinx()
            target = right_ax
        name = series.get("name")
        target.plot(x, y, label=name, marker="o" if len(y) <= 20 else None)
        band_low = series.get("band_low")
        band_high = series.get("band_high")
        if band_low is not None and band_high is not None:
            low = _numeric(band_low)
            high = _numeric(band_high)
            size = min(len(x), len(low), len(high))
            if size:
                target.fill_between(
                    x[:size],
                    low[:size],
                    high[:size],
                    alpha=0.2,
                    label=f"{name} 25–75%" if name else None,
                )
        if name:
            if target is ax:
                left_labels.append(str(name))
            else:
                right_labels.append(str(name))
    reference = chart.get("reference_line") or []
    if reference:
        rx = [point.get("x") for point in reference]
        ry = [point.get("y") for point in reference]
        ax.plot(rx, ry, color="black", linewidth=1.2)
    _apply_labels(ax, chart)
    if right_ax is not None:
        if chart.get("y_label_right"):
            right_ax.set_ylabel(str(chart["y_label_right"]))
    handles = ax.get_legend_handles_labels()[0]
    labels = ax.get_legend_handles_labels()[1]
    if right_ax is not None:
        r_handles, r_labels = right_ax.get_legend_handles_labels()
        handles.extend(r_handles)
        labels.extend(r_labels)
    if handles:
        ax.legend(handles, labels, fontsize=8)
    return right_ax or ax


def _plot_histogram(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt, np
    bins = list(chart.get("bins") or [])
    if bins:
        widths = [float(b.get("x1", 0.0)) - float(b.get("x0", 0.0)) for b in bins]
        centers = [
            (float(b.get("x0", 0.0)) + float(b.get("x1", 0.0))) / 2.0 for b in bins
        ]
        densities = [float(b.get("density", 0.0)) for b in bins]
        ax.bar(centers, densities, width=widths, align="center", alpha=0.65, color="steelblue")
    reference = chart.get("reference_line") or []
    if reference:
        ax.plot(
            [point.get("x") for point in reference],
            [point.get("y") for point in reference],
            color="black",
            linewidth=1.5,
        )
    _apply_labels(ax, chart)
    if not bins:
        ax.set_axis_off()
    return ax


def _plot_scatter(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt
    for series in chart.get("series") or []:
        x_raw, y_raw = _series_xy(series, chart)
        pairs = []
        for xv, yv in zip(x_raw, y_raw, strict=False):
            if xv is None or np.isnan(yv):
                continue
            try:
                xf = float(xv)
            except (TypeError, ValueError):
                continue
            if np.isfinite(xf) and np.isfinite(yv):
                pairs.append((xf, yv))
        if pairs:
            px, py = zip(*pairs, strict=True)
            ax.scatter(px, py, s=16, alpha=0.7, label=series.get("name"))
    reference = chart.get("reference_line") or []
    if reference:
        ax.plot(
            [point.get("x") for point in reference],
            [point.get("y") for point in reference],
            color="black",
            linewidth=1.3,
        )
    _apply_labels(ax, chart)
    if chart.get("series") and ax.get_legend_handles_labels()[0]:
        ax.legend(fontsize=8)
    if not chart.get("series"):
        ax.set_axis_off()
    return ax


def _plot_boxplot(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt, np
    boxes = list(chart.get("boxes") or [])
    if not boxes:
        _apply_labels(ax, chart)
        ax.set_axis_off()
        return ax
    stats = []
    labels: list[str] = []
    for box in boxes:
        labels.append(str(box.get("label") or ""))
        stats.append(
            {
                "whislo": float(box.get("min", 0.0)),
                "q1": float(box.get("q1", 0.0)),
                "med": float(box.get("median", 0.0)),
                "q3": float(box.get("q3", 0.0)),
                "whishi": float(box.get("max", 0.0)),
                "fliers": _numeric(box.get("outliers")),
            }
        )
    ax.bxp(stats, showfliers=True, widths=0.5)
    ax.set_xticks(range(1, len(labels) + 1))
    ax.set_xticklabels(labels, rotation=30 if len(labels) > 5 else 0)
    _apply_labels(ax, chart)
    return ax


def _plot_errorbar(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt, np
    for series in chart.get("series") or []:
        x, y = _series_xy(series, chart)
        low = _numeric(series.get("yerr_low"))
        high = _numeric(series.get("yerr_high"))
        size = len(y)
        low = (low + [0.0] * size)[:size]
        high = (high + [0.0] * size)[:size]
        if not low and not high:
            ax.plot(x, y, marker="o", label=series.get("name"))
        else:
            low_arr = [v if v == v and abs(v) != float("inf") else 0.0 for v in low]
            high_arr = [v if v == v and abs(v) != float("inf") else 0.0 for v in high]
            ax.errorbar(
                x,
                y,
                yerr=[low_arr, high_arr],
                fmt="o",
                capsize=4,
                label=series.get("name"),
            )
    _apply_labels(ax, chart)
    reference = chart.get("reference_line") or []
    if reference:
        ax.plot(
            [point.get("x") for point in reference],
            [point.get("y") for point in reference],
            color="black",
            linewidth=1.0,
        )
    if ax.get_legend_handles_labels()[0]:
        ax.legend(fontsize=8)
    if not chart.get("series"):
        ax.set_axis_off()
    return ax


def _plot_heatmap(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    matrix = chart.get("matrix") or []
    if not matrix:
        _apply_labels(ax, chart)
        ax.set_axis_off()
        return ax
    data = [row if len(row) == len(matrix[0]) else row for row in matrix]
    array = np.array(
        [[float(value) if value is not None else float("nan") for value in row] for row in data],
        dtype=float,
    )
    image = ax.imshow(array, cmap="RdBu_r", vmin=-1.0, vmax=1.0)
    plt.colorbar(image, ax=ax, fraction=0.046, pad=0.04)
    x_labels = [str(item) for item in (chart.get("x_labels") or [])]
    y_labels = [str(item) for item in (chart.get("y_labels") or [])]
    if x_labels:
        ax.set_xticks(range(min(len(x_labels), array.shape[1])))
        ax.set_xticklabels(x_labels[: array.shape[1]], fontsize=6, rotation=90)
    if y_labels:
        ax.set_yticks(range(min(len(y_labels), array.shape[0])))
        ax.set_yticklabels(y_labels[: array.shape[0]], fontsize=6)
    _apply_labels(ax, chart)
    return ax


def _plot_bar(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt, np
    categories = chart.get("categories")
    if categories is None:
        categories = chart.get("x")
    values = chart.get("values")
    if values is None:
        series = list(chart.get("series") or [])
        values = series[0].get("values") if series else []
    values_num = _numeric(values)
    if categories is None:
        categories = list(range(len(values_num)))
    categories_list = [str(item) for item in categories]
    size = min(len(categories_list), len(values_num))
    categories_list = categories_list[:size]
    values_num = values_num[:size]
    if not size:
        _apply_labels(ax, chart)
        ax.set_axis_off()
        return ax
    if chart.get("horizontal"):
        ax.barh(categories_list, values_num, color="steelblue")
    else:
        ax.bar(categories_list, values_num, color="steelblue")
        if len(categories_list) > 5:
            ax.tick_params(axis="x", rotation=30)
    _apply_labels(ax, chart)
    return ax


def _plot_grouped_bar(ax: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    del plt
    categories = chart.get("categories")
    if categories is None:
        categories = chart.get("x")
    groups = list(chart.get("groups") or [])
    if not groups:
        groups = list(chart.get("series") or [])
    if categories is None or not groups:
        _apply_labels(ax, chart)
        ax.set_axis_off()
        return ax
    labels = [str(item) for item in categories]
    n_groups = len(groups)
    x = np.arange(len(labels), dtype=float)
    width = 0.8 / max(1, n_groups)
    for index, group in enumerate(groups):
        values = _numeric(group.get("values"))
        size = min(len(labels), len(values))
        offset = (index - (n_groups - 1) / 2.0) * width
        ax.bar(
            x[:size] + offset,
            values[:size],
            width=width,
            label=str(group.get("name") or f"group {index + 1}"),
        )
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=30 if len(labels) > 5 else 0)
    _apply_labels(ax, chart)
    ax.legend(fontsize=8)
    return ax


def _plot_qq_grid(fig: Any, chart: dict[str, Any], plt: Any, np: Any) -> Any:
    panels = list(chart.get("panels") or [])
    if chart.get("title"):
        fig.suptitle(str(chart["title"]))
    if not panels:
        ax = fig.add_subplot(111)
        ax.set_axis_off()
        return fig
    n = len(panels)
    ncols = min(4, n)
    nrows = (n + ncols - 1) // ncols
    axes = fig.subplots(nrows, ncols, squeeze=False)
    flat = list(axes.ravel())
    for index, panel in enumerate(panels):
        ax = flat[index]
        if not isinstance(panel, dict):
            ax.set_axis_off()
            continue
        kind = str(panel.get("kind") or "")
        if kind == "scatter":
            _plot_scatter(ax, panel, plt, np)
        elif kind == "line":
            _plot_line(ax, panel, plt, np)
        elif kind == "histogram":
            _plot_histogram(ax, panel, plt, np)
        elif kind == "boxplot":
            _plot_boxplot(ax, panel, plt, np)
        elif kind == "errorbar":
            _plot_errorbar(ax, panel, plt, np)
        else:
            logger.warning("Unknown chart kind in qq_grid panel: %s", kind)
            ax.set_axis_off()
    for ax in flat[n:]:
        ax.set_axis_off()
    fig.tight_layout()
    return fig


def _build_figure(chart: dict[str, Any], plt: Any, np: Any) -> Any:
    kind = str(chart.get("kind") or "")
    if kind == "qq_grid":
        fig = plt.figure(figsize=(12, max(3, 3 * ((len(chart.get("panels") or []) + 3) // 4))))
        return _plot_qq_grid(fig, chart, plt, np)

    figsize = (10, 5)
    if kind == "heatmap":
        figsize = (9, 7)
    fig, ax = plt.subplots(figsize=figsize)
    draw = {
        "line": _plot_line,
        "dual_line": lambda axis, spec, pl, numpy: _plot_line(axis, spec, pl, numpy, dual=True),
        "histogram": _plot_histogram,
        "scatter": _plot_scatter,
        "boxplot": _plot_boxplot,
        "errorbar": _plot_errorbar,
        "heatmap": _plot_heatmap,
        "bar": _plot_bar,
        "grouped_bar": _plot_grouped_bar,
    }.get(kind)
    if draw is None:
        plt.close(fig)
        logger.warning("Unknown chart kind, skipped: %s", kind)
        return None
    draw(ax, chart, plt, np)
    if kind != "qq_grid":
        fig.tight_layout()
    return fig


def export_charts(charts: list[dict[str, Any]], out_dir: Path) -> list[str]:
    """Render every supported ChartSpec to PNG in ``out_dir``.

    Unknown kinds are skipped with a warning; a rendering error propagates
    after closing the figure so the caller can classify partial vs error.
    ``out_dir`` is created lazily only when the first PNG is actually saved.
    """
    plt, np = _imports()
    out_dir = Path(out_dir)
    used: set[str] = set()
    for index, chart in enumerate(charts or []):
        if not isinstance(chart, dict):
            logger.warning("Skipping non-dict chart payload at index %s", index)
            continue
        kind = str(chart.get("kind") or "")
        fig = None
        try:
            fig = _build_figure(chart, plt, np)
            if fig is None:
                continue
            out_dir.mkdir(parents=True, exist_ok=True)
            destination = out_dir / _safe_name(chart, index, used)
            fig.savefig(destination, dpi=160, bbox_inches="tight")
        finally:
            if fig is not None:
                try:
                    plt.close(fig)
                except Exception:  # noqa: BLE001
                    pass
            for number in list(plt.get_fignums()):
                try:
                    plt.close(number)
                except Exception:  # noqa: BLE001
                    pass
    if not out_dir.is_dir():
        return []
    return sorted(path.name for path in out_dir.glob("*.png") if path.is_file())


__all__ = ["export_charts"]
