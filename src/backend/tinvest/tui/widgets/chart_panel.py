"""Chart list + preview pane."""

from __future__ import annotations

import os
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from tinvest.tui.render import render_chart


class ChartPanel(Horizontal):
    """Left: chart titles. Right: width-aware Rich rendering."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.charts: list[dict[str, Any]] = []
        self.current = 0

    def compose(self) -> ComposeResult:
        yield OptionList(id="chart-list")
        with VerticalScroll(id="chart-scroll"):
            yield Static("Графиков пока нет.", id="chart-body")

    def set_charts(self, charts: list[dict[str, Any]]) -> None:
        self.charts = charts
        self.current = 0
        options = self.query_one("#chart-list", OptionList)
        options.clear_options()
        if not charts:
            self.query_one("#chart-body", Static).update("Графиков пока нет.")
            return
        for chart in charts:
            options.add_option(Option(str(chart.get("title") or chart.get("id")), id=str(chart.get("id"))))
        options.highlighted = 0
        self._render_current()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id is None:
            return
        for index, chart in enumerate(self.charts):
            if str(chart.get("id")) == event.option.id:
                self.current = index
                self._render_current()
                return

    def on_resize(self) -> None:
        narrow = self.size.width < 64
        self.query_one("#chart-list").display = not narrow
        if self.charts:
            self._render_current()

    def next_chart(self) -> None:
        self._cycle(1)

    def previous_chart(self) -> None:
        self._cycle(-1)

    def _cycle(self, delta: int) -> None:
        if not self.charts:
            return
        self.current = (self.current + delta) % len(self.charts)
        options = self.query_one("#chart-list", OptionList)
        options.highlighted = self.current
        self._render_current()

    def _render_current(self) -> None:
        if not self.charts:
            return
        chart = self.charts[min(self.current, len(self.charts) - 1)]
        scroll = self.query_one("#chart-scroll")
        width = scroll.size.width or self.size.width or 100
        height = scroll.size.height or 24
        if width <= 0:
            width = 100
        renderable = render_chart(
            chart,
            width=width,
            height=max(10, height),
            color=not os.getenv("NO_COLOR"),
            unicode=not os.getenv("TINVEST_ASCII"),
        )
        self.query_one("#chart-body", Static).update(renderable)
