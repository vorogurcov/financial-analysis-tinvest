"""Inline run card: phases, elapsed time, terminal status, summary and charts."""

from __future__ import annotations

import math
import os
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.text import Text
from textual.widgets import Static

from tinvest.runs.models import CANCELED, DONE, ERROR, Run
from tinvest.tui.design.text import Glyphs, duration_between, mode_label, status_label
from tinvest.tui.render import render_chart, render_summary
from tinvest.tui.theme import is_ascii, use_color

INLINE_CHART_HEIGHT = 16
EXPLICIT_CHART_HEIGHT = 30

_STATUS_STYLES = {
    "queued": "dim",
    "preparing_sample": "cyan",
    "running": "cyan",
    DONE: "green",
    ERROR: "red",
    CANCELED: "yellow",
}


def _fmt_number(value: Any, digits: int = 3) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "—"
    if abs(number) >= 1_000_000 or (0 < abs(number) < 0.001):
        return f"{number:.{digits}e}"
    text = f"{number:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


class RunCard(Static):
    """A single run rendered as a bordered card.

    While the run is active only this widget is re-rendered on each poll tick;
    the rest of the transcript is untouched.
    """

    can_focus = False
    DEFAULT_CSS = """
    RunCard {
        height: auto;
        padding: 0 1;
        margin-bottom: 0;
    }
    RunCard.search-hit {
        background: $accent 25%;
    }
    """

    def __init__(
        self,
        run: Run,
        *,
        output_mode: str = "data",
        force_charts: bool = False,
        chart_height: int = INLINE_CHART_HEIGHT,
        entry_index: int | None = None,
        cancel_requested: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__("", **kwargs)
        self.run = run
        self.output_mode = output_mode
        self.force_charts = force_charts
        self.chart_height = chart_height
        self.entry_index = entry_index
        self.cancel_requested = cancel_requested
        # Only the newest card explains where the hidden charts are.
        self.show_charts_hint = False

    # ------------------------------------------------------------------
    # public API

    def set_run(self, run: Run) -> None:
        self.run = run
        self.refresh_render()

    def set_output_mode(self, output_mode: str) -> None:
        self.output_mode = output_mode
        self.refresh_render()

    def set_show_charts_hint(self, value: bool) -> None:
        if value == self.show_charts_hint:
            return
        self.show_charts_hint = value
        self.refresh_render()

    def set_force_charts(self, value: bool) -> None:
        self.force_charts = value
        # An explicit /charts is a "show me properly" action, not the compact
        # inline preview; leaving it resets the height for the next mode.
        self.chart_height = EXPLICIT_CHART_HEIGHT if value else INLINE_CHART_HEIGHT
        self.refresh_render()

    def on_mount(self) -> None:
        self.refresh_render()

    def on_resize(self) -> None:
        if self.is_mounted:
            self.refresh_render()

    def refresh_render(self) -> None:
        width = self._content_width()
        self.update(self._build(width))

    # ------------------------------------------------------------------
    # rendering

    def _content_width(self) -> int:
        width = self.size.width
        if not width:
            width = self.app.size.width - 4
        return max(40, width - 2)

    def _status_style(self) -> str:
        return _STATUS_STYLES.get(self.run.status, "")

    def _header(self, width: int) -> Panel:
        glyphs = Glyphs(unicode=not is_ascii())
        run = self.run
        title = Text(
            f"RUN {glyphs.bullet} #{run.id[:8]} · {run.experiment} · {mode_label(run.mode)}",
            style="bold",
        )
        status = Text(status_label(run.status), style=self._status_style())
        if self.cancel_requested and self.run.status not in (DONE, ERROR, CANCELED):
            status = Text("останавливаю…", style="yellow")
        lines: list[RenderableType] = [
            Text.assemble(("Статус: ", "dim"), status),
        ]
        detail = self._detail_line()
        if detail:
            # The digest carries result names and numbers; keep it bright
            # like the summary table instead of dimming the whole line.
            lines.append(Text(detail, style="white"))
        body = Group(*lines)
        return Panel(
            body,
            title=title,
            border_style=self._status_style() or "cyan",
            padding=(0, 1),
            expand=True,
        )

    def _detail_line(self) -> str:
        run = self.run
        parts: list[str] = []
        sample = run.sample or {}
        portfolio = sample.get("portfolio") if isinstance(sample, dict) else None
        if isinstance(portfolio, dict) and portfolio.get("name"):
            parts.append(f"Портфель: {portfolio['name']}")
        meta = run.sample_meta or {}
        if meta.get("n_tickers"):
            parts.append(f"Тикеров: {meta['n_tickers']}")
        summary = run.summary
        if isinstance(summary, dict):
            for key, label in (
                ("coef_b", "коэффициент B"),
                ("mean_pair_corr", "средняя корреляция"),
                ("auc_hgb", "AUC HGB"),
                ("median_ann_vol", "мед. волатильность"),
            ):
                if summary.get(key) is not None:
                    parts.append(f"{label}: {_fmt_number(summary[key])}")
                    break
        elapsed = duration_between(run.started_at, run.finished_at)
        if run.started_at is not None:
            parts.append(elapsed)
        return " · ".join(parts)

    def _build(self, width: int) -> RenderableType:
        parts: list[RenderableType] = [self._header(width)]
        run = self.run
        if run.status == ERROR and run.error:
            first = run.error.strip().splitlines()[0] if run.error.strip() else "Неизвестная ошибка"
            parts.append(Text(f"✗ {first}", style="red"))
            parts.append(Text("Подробности — в /log.", style="dim"))
            return Group(*parts)
        if run.status == CANCELED:
            parts.append(Text(f"⚠ {run.message or 'Отменено пользователем'}", style="yellow"))
            return Group(*parts)
        if run.summary is not None:
            try:
                parts.append(
                    render_summary(run.summary, message=run.message, width=width)
                )
            except Exception:  # noqa: BLE001 — a broken payload must not kill the feed
                parts.append(Text("⚠ не удалось отрисовать сводку", style="yellow"))
        elif run.status == DONE:
            parts.append(Text(run.message or "Сводка пуста.", style="dim"))
        elif run.message:
            parts.append(Text(run.message, style="yellow"))
        if run.status == DONE and run.charts:
            if self._show_charts():
                parts.extend(self._charts(width))
            elif self.show_charts_hint:
                hint = (
                    "Графики сохраняются в папку (ссылка в чате). /charts — "
                    "показать в TUI, /settings — изменить режим."
                    if self.output_mode == "save"
                    else "Графики скрыты (режим data). /charts — показать, "
                    "/settings output charts — всегда показывать."
                )
                parts.append(Text(hint, style="dim"))
        return Group(*parts)

    def _show_charts(self) -> bool:
        return self.force_charts or self.output_mode == "charts"

    def _charts(self, width: int) -> list[RenderableType]:
        rendered: list[RenderableType] = []
        color = use_color()
        unicode = not is_ascii() and not os.getenv("TINVEST_ASCII")
        for chart in self.run.charts:
            try:
                rendered.append(
                    render_chart(
                        chart,
                        width=width,
                        height=self.chart_height,
                        color=color,
                        unicode=unicode,
                    )
                )
            except Exception:  # noqa: BLE001 — one bad chart must not break the run
                rendered.append(Text("⚠ не удалось отрисовать график", style="yellow"))
        return rendered
