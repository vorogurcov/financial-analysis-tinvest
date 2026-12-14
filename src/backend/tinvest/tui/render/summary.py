"""Summary payload → Rich table/cards."""

from __future__ import annotations

import json
import math
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

_LABELS = {
    "n_tickers": "Тикеров",
    "n_pairs": "Пар",
    "n_returns": "Наблюдений",
    "n_days": "Дней",
    "n_rows": "Строк",
    "mean_pair_corr": "Средняя попарная корреляция",
    "mean_pair_corr_low_vol": "Средняя корреляция при низкой RV",
    "mean_pair_corr_high_vol": "Средняя корреляция при высокой RV",
    "p_value_b": "p-value коэффициента",
    "median_ann_vol": "Медианная годовая волатильность",
    "highest_vol_sector_group": "Самый волатильный сектор",
    "base_r_squared": "R² базовой регрессии",
    "jarque_bera_reject_share": "Доля отклонений Jarque–Bera",
    "coef_a": "Коэффициент A",
    "coef_b": "Коэффициент B",
    "coef_c": "Коэффициент C",
    "p_value_a": "p-value A",
    "p_value_c": "p-value C",
    "spearman_median": "Медианный Spearman",
    "spearman_positive_share": "Доля положительных Spearman",
    "gate_passed": "Порог качества пройден",
    "hgb_beats_baseline": "HGB лучше опоры",
    "auc_rv_21": "AUC rv_21",
    "auc_logit": "AUC logit",
    "auc_hgb": "AUC HGB",
    "compare": "Сравнение с рынком",
    "test": "Тест",
    "share_rejected": "Доля отклонений",
    "p_median": "Медиана p",
    "p_value": "p-value",
    "alpha": "Alpha",
    "beta": "Beta",
    "pearson": "Pearson",
    "r_squared": "R²",
    "resid_vol": "Остаточная волатильность",
}


def render_summary(
    summary: dict[str, Any] | list[Any] | None,
    *,
    message: str | None = None,
    width: int = 100,
) -> RenderableType:
    parts: list[RenderableType] = []
    if message:
        parts.append(
            Panel(
                Text(message, style="yellow"),
                title="Сообщение",
                border_style="yellow",
                padding=(0, 1),
            )
        )
    if summary is None:
        parts.append(Text("Сводка появится после завершения прогона.", style="dim"))
    elif isinstance(summary, list):
        parts.append(_render_records(summary, width=width))
    elif isinstance(summary, dict):
        parts.extend(_render_mapping(summary, width=width))
    else:
        parts.append(Text(str(summary), style="dim"))
    return Group(*parts)


def _render_mapping(summary: dict[str, Any], *, width: int) -> list[RenderableType]:
    flat: dict[str, Any] = {}
    nested: list[tuple[str, dict[str, Any]]] = []
    for key, value in summary.items():
        if isinstance(value, dict):
            nested.append((key, value))
        else:
            flat[key] = value

    parts: list[RenderableType] = []
    if flat:
        parts.append(_table(flat, width=width))
    for key, value in nested:
        parts.append(Text(_LABELS.get(key, key), style="bold white"))
        parts.append(_table(value, width=width))
    if not flat and not nested:
        parts.append(Text("Пустая сводка", style="dim"))
    return parts


def _table(values: dict[str, Any], *, width: int) -> Table:
    table = Table(show_header=False, box=None, expand=True, padding=(0, 1))
    # Result rows are the payload of a run: keep both the metric name and its
    # value at full contrast instead of dimming the labels.
    table.add_column("Показатель", style="white", no_wrap=True)
    table.add_column("Значение", justify="right", style="white")
    for key, value in values.items():
        table.add_row(_LABELS.get(key, key), _format_value(value, width=width))
    return table


def _render_records(records: list[Any], *, width: int) -> RenderableType:
    rows = [record for record in records if isinstance(record, dict)]
    if not rows:
        return Text("Пустая сводка", style="dim")
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    table = Table(show_header=True, box=None, expand=True, padding=(0, 1))
    for column in columns:
        table.add_column(_LABELS.get(column, column), overflow="fold")
    for row in rows[:12]:
        table.add_row(*(_format_value(row.get(column), width=max(12, width // max(1, len(columns)))) for column in columns))
    if len(rows) > 12:
        table.caption = f"… ещё {len(rows) - 12} строк"
    return table


def _format_value(value: Any, *, width: int) -> Text:
    if value is None:
        return Text("—", style="dim")
    if isinstance(value, bool):
        return Text("да" if value else "нет")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if not math.isfinite(number):
            return Text("—", style="dim")
        if abs(number) >= 1_000_000 or (0 < abs(number) < 0.001):
            return Text(f"{number:.3e}")
        text = f"{number:.4f}".rstrip("0").rstrip(".")
        return Text(text or "0")
    if isinstance(value, (list, tuple)):
        if not value:
            return Text("—", style="dim")
        preview = ", ".join(_plain(item, 14) for item in list(value)[:5])
        suffix = f" … (+{len(value) - 5})" if len(value) > 5 else ""
        return Text(_clip(preview + suffix, width))
    if isinstance(value, dict):
        try:
            raw = json.dumps(value, ensure_ascii=False, default=str)
        except TypeError:
            raw = str(value)
        return Text(_clip(raw, width))
    return Text(_clip(str(value), width))


def _plain(value: Any, limit: int) -> str:
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:.3g}"
    return _clip(str(value), limit)


def _clip(text: str, width: int) -> str:
    limit = max(8, min(width - 4, 80))
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def summary_lines(summary: dict[str, Any] | list[Any] | None) -> list[str]:
    """Plain ``metric — value`` lines for the clipboard.

    The summary table is a Rich renderable: Textual can display it but cannot
    copy it. ``/copy`` needs a plain-text representation of the same labels and
    values, one metric per line.
    """
    if isinstance(summary, dict):
        return _copy_mapping_lines(summary)
    if isinstance(summary, list):
        lines: list[str] = []
        for index, record in enumerate(summary, 1):
            if not isinstance(record, dict):
                continue
            for key, value in record.items():
                lines.append(
                    f"{index}. {_LABELS.get(key, key)} — {_copy_value(value)}"
                )
        return lines
    return []


def _copy_mapping_lines(values: dict[str, Any], prefix: str = "") -> list[str]:
    lines: list[str] = []
    for key, value in values.items():
        label = _LABELS.get(key, key)
        if isinstance(value, dict):
            lines.extend(_copy_mapping_lines(value, prefix=f"{prefix}{label}. "))
        else:
            lines.append(f"{prefix}{label} — {_copy_value(value)}")
    return lines


def _copy_value(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return "—"
        if abs(number) >= 1_000_000 or (0 < abs(number) < 0.001):
            return f"{number:.3e}"
        text = f"{number:.4f}".rstrip("0").rstrip(".")
        return text or "0"
    if isinstance(value, (list, tuple)):
        return ", ".join(_copy_value(item) for item in value) if value else "—"
    if isinstance(value, dict):
        return (
            "; ".join(
                f"{_LABELS.get(key, key)}: {_copy_value(item)}"
                for key, item in value.items()
            )
            or "—"
        )
    return str(value)
