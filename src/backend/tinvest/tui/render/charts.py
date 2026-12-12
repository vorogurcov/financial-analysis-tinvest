"""ChartSpec → Rich renderables.

Pure functions: no Textual, no I/O, no matplotlib. Every renderer accepts the
JSON-ish ``ChartSpec`` dict from the backend and degrades to a table when the
terminal is too narrow or the chart shape is not supported.
"""

from __future__ import annotations

from collections.abc import Sequence
import math
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

_SPARK_UNICODE = "▁▂▃▄▅▆▇█"
_SPARK_ASCII = ".:-=+*#%"
_MARKERS = "•*+×"


def render_chart(
    chart: dict[str, Any],
    *,
    width: int = 100,
    height: int = 24,
    color: bool = True,
    unicode: bool = True,
) -> RenderableType:
    """Render one ``ChartSpec`` dict as a terminal panel."""
    width = max(30, width)
    kind = str(chart.get("kind") or "")
    renderer = _RENDERERS.get(kind)
    if renderer is None:
        body: RenderableType = _unknown(chart, width=width, height=height)
    else:
        body = renderer(chart, width=width, height=height, color=color, unicode=unicode)
    title = str(chart.get("title") or chart.get("id") or kind or "График")
    border = "cyan" if color else "white"
    return Panel(
        body,
        title=Text(title, style="bold"),
        border_style=border,
        padding=(0, 1),
        expand=True,
    )


# ---------------------------------------------------------------------------
# helpers


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _fmt(value: Any, digits: int = 3) -> str:
    number = _finite(value)
    if number is None:
        return "—"
    if abs(number) >= 1_000_000 or (0 < abs(number) < 0.001):
        return f"{number:.{digits}e}"
    text = f"{number:.{digits}f}"
    text = text.rstrip("0").rstrip(".")
    return text or "0"


def _short(text: Any, limit: int) -> str:
    value = str(text)
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _sparkline(
    values: Sequence[Any],
    *,
    width: int,
    unicode: bool = True,
    color: bool = True,
) -> Text:
    finite = [value for value in (_finite(item) for item in values) if value is not None]
    if not finite:
        return Text("—", style="dim")
    points = _downsample(values, width)
    points = [value for value in points if value is not None]
    if not points:
        return Text("—", style="dim")
    low, high = min(points), max(points)
    levels = _SPARK_UNICODE if unicode else _SPARK_ASCII
    if high == low:
        chars = [levels[len(levels) // 2]] * len(points)
    else:
        chars = [
            levels[min(len(levels) - 1, max(0, int((value - low) / (high - low) * (len(levels) - 1))))]
            for value in points
        ]
    style = "cyan" if color else ""
    return Text("".join(chars), style=style)


def _downsample(values: Sequence[Any], width: int) -> list[float | None]:
    if width <= 0:
        return []
    if len(values) <= width:
        return [_finite(value) for value in values]
    step = len(values) / width
    result: list[float | None] = []
    for index in range(width):
        left = int(index * step)
        right = max(left + 1, int((index + 1) * step))
        chunk = [_finite(value) for value in values[left:right]]
        chunk = [value for value in chunk if value is not None]
        result.append(sum(chunk) / len(chunk) if chunk else None)
    return result


def _bar(value: float, maximum: float, width: int, *, unicode: bool = True) -> str:
    if width <= 0:
        return ""
    ratio = abs(value) / maximum if maximum else 0.0
    length = max(0, min(width, int(round(ratio * width))))
    char = "█" if unicode else "#"
    return char * length


def _signed_style(value: float, color: bool) -> str:
    if not color:
        return ""
    return "green" if value >= 0 else "red"


def _limit_rows(rows: list[Any], height: int, minimum: int = 4) -> tuple[list[Any], int]:
    limit = max(minimum, height)
    if len(rows) <= limit:
        return rows, 0
    return rows[:limit], len(rows) - limit


# ---------------------------------------------------------------------------
# bar / grouped_bar / errorbar


def _bar_chart(chart: dict[str, Any], *, width: int, height: int, color: bool, unicode: bool) -> RenderableType:
    labels = [str(value) for value in (chart.get("categories") or chart.get("x") or [])]
    values: list[Any] = list(chart.get("values") or [])
    if not values:
        series = chart.get("series") or []
        if series:
            values = list(series[0].get("values") or [])
    if not labels:
        labels = [str(index + 1) for index in range(len(values))]
    pairs = [(label, _finite(value)) for label, value in zip(labels, values)]
    if not pairs:
        return _empty("Нет данных")

    maximum = max((abs(value) for _, value in pairs if value is not None), default=0.0) or 1.0
    label_width = min(max((len(label) for label, _ in pairs), default=2), max(8, width // 3))
    bar_width = max(8, width - label_width - 18)
    rows: list[RenderableType] = []
    for label, value in pairs:
        line = Text()
        line.append(_short(label, label_width).ljust(label_width), style="bold")
        line.append(" ")
        if value is None:
            line.append("—", style="dim")
        else:
            line.append(_bar(value, maximum, bar_width, unicode=unicode), style=_signed_style(value, color))
            line.append(f" {_fmt(value)}", style="dim")
        rows.append(line)

    rows, hidden = _limit_rows(rows, max(4, height - 4))
    if hidden:
        rows.append(Text(f"… ещё {hidden}", style="dim"))
    if chart.get("y_label"):
        rows.append(Text(str(chart["y_label"]), style="dim"))
    return Group(*rows)


def _grouped_bar_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    categories = [str(value) for value in (chart.get("categories") or [])]
    groups = chart.get("groups") or []
    if not categories or not groups:
        return _empty("Нет данных")
    all_values = [
        value
        for group in groups
        for value in (_finite(item) for item in (group.get("values") or []))
        if value is not None
    ]
    maximum = max((abs(value) for value in all_values), default=0.0) or 1.0
    bar_width = max(6, width - 34)
    lines: list[RenderableType] = []
    for index, category in enumerate(categories):
        lines.append(Text(_short(category, width - 2), style="bold"))
        for group in groups:
            values = group.get("values") or []
            value = _finite(values[index]) if index < len(values) else None
            line = Text("  ")
            line.append(_short(group.get("name", "?"), 18).ljust(18), style="dim")
            if value is None:
                line.append("—", style="dim")
            else:
                line.append(_bar(value, maximum, bar_width, unicode=unicode), style=_signed_style(value, color))
                line.append(f" {_fmt(value)}", style="dim")
            lines.append(line)
    lines, hidden = _limit_rows(lines, max(4, height - 2), minimum=6)
    if hidden:
        lines.append(Text(f"… ещё {hidden} строк", style="dim"))
    return Group(*lines)


def _errorbar_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    series = (chart.get("series") or [{}])[0]
    values = list(series.get("values") or [])
    x_labels = [str(value) for value in (chart.get("x") or [])]
    if not x_labels:
        x_labels = [str(index + 1) for index in range(len(values))]
    lows = list(series.get("yerr_low") or [])
    highs = list(series.get("yerr_high") or [])

    rows: list[tuple[str, float, float, float]] = []
    for index, raw in enumerate(values):
        mean = _finite(raw)
        if mean is None:
            continue
        err_low = _finite(lows[index]) if index < len(lows) else None
        err_high = _finite(highs[index]) if index < len(highs) else None
        low = mean - (err_low or 0.0)
        high = mean + (err_high or 0.0)
        label = x_labels[index] if index < len(x_labels) else str(index + 1)
        rows.append((label, mean, low, high))
    if not rows:
        return _empty("Нет оценок")

    low_all = min(row[2] for row in rows)
    high_all = max(row[3] for row in rows)
    span = high_all - low_all or 1.0
    label_width = min(max(len(row[0]) for row in rows), max(8, width // 4))
    compact = width < 64
    range_width = max(8, width - label_width - 38) if not compact else 0
    body: list[RenderableType] = []
    for label, mean, low, high in rows:
        line = Text()
        line.append(_short(label, label_width).ljust(label_width), style="bold")
        line.append(f" {_fmt(mean):>10}", style=_signed_style(mean, color))
        line.append(f" [{_fmt(low)}, {_fmt(high)}]".ljust(24), style="dim")
        if not compact:
            canvas = ["─"] * range_width
            for position, char in (
                (int((low - low_all) / span * (range_width - 1)), "├"),
                (int((mean - low_all) / span * (range_width - 1)), "●"),
                (int((high - low_all) / span * (range_width - 1)), "┤"),
            ):
                canvas[max(0, min(range_width - 1, position))] = char
            line.append("".join(canvas), style="cyan" if color else "")
        body.append(line)
    body, hidden = _limit_rows(body, max(4, height - 4))
    if hidden:
        body.append(Text(f"… ещё {hidden}", style="dim"))
    return Group(*body)


# ---------------------------------------------------------------------------
# boxplot


def _boxplot_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    boxes = chart.get("boxes") or []
    if not boxes:
        return _empty("Нет распределений")
    parsed: list[tuple[str, float, float, float, float, float]] = []
    for box in boxes:
        label = str(box.get("label", "?"))
        values = [_finite(box.get(key)) for key in ("min", "q1", "median", "q3", "max")]
        if any(value is None for value in values):
            continue
        parsed.append((label, values[0], values[1], values[2], values[3], values[4]))  # type: ignore[arg-type]
    if not parsed:
        return _empty("Нет распределений")

    low = min(item[1] for item in parsed)
    high = max(item[5] for item in parsed)
    span = high - low or 1.0
    label_width = min(max(len(item[0]) for item in parsed), max(8, width // 4))
    range_width = max(10, width - label_width - 14)

    lines: list[RenderableType] = []
    for label, box_min, q1, median, q3, box_max in parsed:
        canvas = ["─"] * range_width
        for value, char in ((box_min, "|"), (q1, "["), (median, "|"), (q3, "]"), (box_max, "|")):
            position = int((value - low) / span * (range_width - 1))
            canvas[max(0, min(range_width - 1, position))] = char
        line = Text()
        line.append(_short(label, label_width).ljust(label_width), style="bold")
        line.append(" ")
        line.append("".join(canvas), style="cyan" if color else "")
        line.append(f"  med={_fmt(median)}", style="dim")
        lines.append(line)
    lines, hidden = _limit_rows(lines, max(4, height - 4))
    if hidden:
        lines.append(Text(f"… ещё {hidden}", style="dim"))
    lines.append(Text("| min  [ q1  | median  ] q3  | max", style="dim"))
    return Group(*lines)


# ---------------------------------------------------------------------------
# histogram


def _histogram_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    bins = [
        (float(item["x0"]), float(item["x1"]), float(item["density"]))
        for item in (chart.get("bins") or [])
        if _finite(item.get("x0")) is not None
        and _finite(item.get("x1")) is not None
        and _finite(item.get("density")) is not None
    ]
    if not bins:
        return _empty("Нет бинов")
    visual = max(6, min(len(bins), max(8, height - 4), max(8, width // 3)))
    step = len(bins) / visual
    buckets: list[tuple[float, float]] = []
    for index in range(visual):
        left = int(index * step)
        right = max(left + 1, int((index + 1) * step))
        chunk = bins[left:right]
        center = (chunk[0][0] + chunk[-1][1]) / 2.0
        # Density is per unit; sum(density * bin width) is the visual mass.
        mass = sum(density * (x1 - x0) for x0, x1, density in chunk)
        buckets.append((center, mass))
    maximum = max((mass for _, mass in buckets), default=0.0) or 1.0
    bar_width = max(8, width - 20)
    lines: list[RenderableType] = []
    for center, mass in buckets:
        line = Text(f"{_fmt(center):>8} ", style="dim")
        line.append(_bar(mass, maximum, bar_width, unicode=unicode), style="cyan" if color else "")
        lines.append(line)
    if chart.get("reference_line"):
        lines.append(Text("Пунктиром показано нормальное распределение N(0,1).", style="dim"))
    if chart.get("y_label"):
        lines.append(Text(str(chart["y_label"]), style="dim"))
    return Group(*lines)


# ---------------------------------------------------------------------------
# heatmap


def _heatmap_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    matrix = chart.get("matrix") or []
    if not matrix:
        return _empty("Матрица пуста")
    labels = [str(value) for value in (chart.get("y_labels") or chart.get("x_labels") or [])]
    size = len(matrix)
    cell_width = 2
    label_width = min(8, max(4, max((len(_ticker_label(label)) for label in labels), default=4)))
    max_cells = max(4, (width - label_width - 4) // cell_width)
    if size > min(max_cells, 24):
        return _top_pairs(chart, width=width, height=height, color=color)

    def ticker(index: int) -> str:
        return _ticker_label(labels[index]) if index < len(labels) else str(index + 1)

    header = Text(" " * (label_width + 1))
    for column in range(size):
        header.append(_short(ticker(column), cell_width).ljust(cell_width), style="bold")
    lines: list[RenderableType] = [header]
    for row_index, row in enumerate(matrix):
        line = Text(ticker(row_index).ljust(label_width) + " ")
        for column, raw in enumerate(row):
            value = _finite(raw)
            if value is None:
                line.append("· ".ljust(cell_width), style="dim")
                continue
            char = _density_char(abs(value))
            style = ""
            if color:
                style = "red" if value > 0 else "blue" if value < 0 else "white"
            line.append((char * cell_width)[:cell_width], style=style)
        lines.append(line)
    lines, hidden = _limit_rows(lines, max(5, height - 2), minimum=5)
    if hidden:
        lines.append(Text(f"… ещё {hidden} строк", style="dim"))
    lines.append(Text("цвет: красный — положительная, синий — отрицательная; '·' — нет данных", style="dim"))
    return Group(*lines)


def _top_pairs(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
) -> RenderableType:
    matrix = chart.get("matrix") or []
    labels = [str(value) for value in (chart.get("y_labels") or chart.get("x_labels") or [])]
    pairs: list[tuple[float, int, int]] = []
    for row_index, row in enumerate(matrix):
        for column, raw in enumerate(row):
            if column <= row_index:
                continue
            value = _finite(raw)
            if value is not None:
                pairs.append((value, row_index, column))
    if not pairs:
        return _empty("Нет пар")
    pairs.sort(reverse=True)
    head = pairs[:10]
    tail = [item for item in pairs[-10:] if item not in head]
    selected = head + tail
    table = Table(show_header=True, box=None, expand=True, padding=(0, 1))
    table.add_column("Тикер A", style="bold")
    table.add_column("Тикер B", style="bold")
    table.add_column("r", justify="right")
    for value, left, right in selected:
        table.add_row(
            _ticker_label(labels[left]) if left < len(labels) else str(left),
            _ticker_label(labels[right]) if right < len(labels) else str(right),
            Text(_fmt(value), style=_signed_style(value, color)),
        )
    note = Text(
        f"Матрица {len(matrix)}×{len(matrix)}: показаны 10 сильнейших прямых и 10 обратных пар.",
        style="dim",
    )
    return Group(note, table)


def _density_char(value: float) -> str:
    chars = " .:-=+*#%@"
    index = min(len(chars) - 1, int(value * (len(chars) - 1)))
    return chars[max(0, index)]


def _ticker_label(label: str) -> str:
    text = label.split("|")[-1].strip() or label
    return _short(text, 6)


# ---------------------------------------------------------------------------
# line / dual_line / scatter / qq_grid


def _series_values(series: dict[str, Any], _fallback_x: Sequence[Any] | None) -> list[Any]:
    return list(series.get("values") or [])


def _line_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    series = chart.get("series") or []
    if not series:
        return _empty("Нет серий")
    compact = width < 70
    spark_width = max(12, width - (28 if compact else 34))
    lines: list[RenderableType] = []
    for index, item in enumerate(series):
        values = _series_values(item, chart.get("x"))
        finite = [value for value in (_finite(v) for v in values) if value is not None]
        line = Text()
        name_width = 18 if compact else 22
        line.append(_short(item.get("name", f"series {index + 1}"), name_width).ljust(name_width), style="bold")
        line.append(" ")
        line.append(_sparkline(values, width=spark_width, unicode=unicode, color=color))
        if finite and not compact:
            line.append(
                f"  min={_fmt(min(finite))} max={_fmt(max(finite))} last={_fmt(finite[-1])}",
                style="dim",
            )
        lines.append(line)
    x_axis = chart.get("x") or []
    if x_axis:
        lines.append(Text(f"x: {_short(x_axis[0], 24)} … {_short(x_axis[-1], 24)}", style="dim"))
    if chart.get("x_label") or chart.get("y_label"):
        lines.append(Text(f"{chart.get('x_label') or ''} → {chart.get('y_label') or ''}", style="dim"))
    return Group(*lines)


def _dual_line_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    return _line_chart(chart, width=width, height=height, color=color, unicode=unicode)


def _scatter_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    series = chart.get("series") or []
    points: list[tuple[float, float, str]] = []
    for index, item in enumerate(series):
        x_values = list(item.get("x") or chart.get("x") or [])
        y_values = list(item.get("values") or [])
        marker = _MARKERS[index % len(_MARKERS)]
        for position, raw_y in enumerate(y_values):
            y = _finite(raw_y)
            x = _finite(x_values[position]) if position < len(x_values) else float(position)
            if x is not None and y is not None:
                points.append((x, y, marker))
    if len(points) < 2:
        return _empty("Недостаточно точек")
    canvas_width = max(10, width - 16)
    canvas_height = max(6, min(16, height - 6))
    lines = _scatter_lines(points, canvas_width, canvas_height, unicode=unicode)
    body: list[RenderableType] = []
    legend = "  ".join(
        f"{_MARKERS[index % len(_MARKERS)]} {_short(item.get('name', '?'), 18)}"
        for index, item in enumerate(series)
    )
    if legend:
        body.append(Text(legend, style="dim"))
    body.append(lines)
    if chart.get("x_label") or chart.get("y_label"):
        body.append(Text(f"{chart.get('x_label') or 'x'} → {chart.get('y_label') or 'y'}", style="dim"))
    return Group(*body)


def _scatter_lines(
    points: list[tuple[float, float, str]],
    width: int,
    height: int,
    *,
    unicode: bool = True,
) -> Text:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    low_x, high_x = min(xs), max(xs)
    low_y, high_y = min(ys), max(ys)
    span_x = high_x - low_x or 1.0
    span_y = high_y - low_y or 1.0
    grid = [[" " for _ in range(width)] for _ in range(height)]
    # Bound work for dense scatter series.
    step = max(1, len(points) // (width * height * 2))
    for x, y, marker in points[::step]:
        column = min(width - 1, max(0, int((x - low_x) / span_x * (width - 1))))
        row = min(height - 1, max(0, int((high_y - y) / span_y * (height - 1))))
        if grid[row][column] == " ":
            grid[row][column] = marker

    axis = "│" if unicode else "|"
    lines: list[Text] = []
    for row_index, row in enumerate(grid):
        if row_index == 0:
            prefix = f"{_fmt(high_y):>8} {axis}"
        elif row_index == height - 1:
            prefix = f"{_fmt(low_y):>8} {axis}"
        else:
            prefix = f"{'':>8} {axis}"
        lines.append(Text(prefix + "".join(row)))
    corner = "└" if unicode else "+"
    lines.append(Text(" " * 9 + corner + ("─" if unicode else "-") * width))
    lines.append(Text(f"{'':>9} {_fmt(low_x)}" + " " * max(1, width - 16) + _fmt(high_x), style="dim"))
    return Text("\n").join(lines)


def _qq_grid_chart(
    chart: dict[str, Any],
    *,
    width: int,
    height: int,
    color: bool,
    unicode: bool,
) -> RenderableType:
    panels = chart.get("panels") or []
    if not panels:
        return _empty("Нет QQ-панелей")
    mini_width = max(14, min(24, (width - 16) // 2))
    mini_height = max(5, min(9, (height - 6) // 2))
    rendered: list[tuple[str, list[str]]] = []
    for panel in panels[:6]:
        series = (panel.get("series") or [{}])[0]
        x_values = list(series.get("x") or [])
        y_values = list(series.get("values") or [])
        points = [
            (_finite(x), _finite(y), "•")
            for x, y in zip(x_values, y_values)
            if _finite(x) is not None and _finite(y) is not None
        ]
        if len(points) < 2:
            continue
        text = _scatter_lines(points, mini_width, mini_height, unicode=unicode)  # type: ignore[arg-type]
        rendered.append((str(panel.get("title") or panel.get("id") or "QQ"), str(text).splitlines()))
    if not rendered:
        return _empty("Нет данных QQ")
    lines: list[RenderableType] = []
    column_width = mini_width + 10
    columns = 2 if width >= 76 else 1
    for index in range(0, len(rendered), columns):
        pair = rendered[index : index + columns]
        headers = "  ".join(f"{name[:column_width]:<{column_width}}" for name, _ in pair)
        lines.append(Text(headers, style="bold"))
        for row_index in range(mini_height + 2):
            row = "  ".join(
                _short(rows[row_index] if row_index < len(rows) else "", column_width).ljust(column_width)
                for _, rows in pair
            )
            lines.append(Text(row))
    if len(panels) > len(rendered):
        lines.append(Text(f"… ещё {len(panels) - len(rendered)} панелей", style="dim"))
    return Group(*lines)


# ---------------------------------------------------------------------------
# fallbacks


def _empty(message: str) -> RenderableType:
    return Text(message, style="dim")


def _unknown(chart: dict[str, Any], *, width: int, height: int) -> RenderableType:
    del height
    return Text(_short(repr(chart), max(20, width - 4)), style="dim")


_RENDERERS = {
    "bar": _bar_chart,
    "grouped_bar": _grouped_bar_chart,
    "errorbar": _errorbar_chart,
    "boxplot": _boxplot_chart,
    "histogram": _histogram_chart,
    "heatmap": _heatmap_chart,
    "line": _line_chart,
    "dual_line": _dual_line_chart,
    "scatter": _scatter_chart,
    "qq_grid": _qq_grid_chart,
}
