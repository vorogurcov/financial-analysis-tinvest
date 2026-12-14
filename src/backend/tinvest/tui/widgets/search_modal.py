"""Ctrl+R search over the current chat and command history."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from tinvest.tui.controllers.transcript import SearchHit


class SearchScreen(ModalScreen[SearchHit | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("down", "next_hit", "Следующее", show=False),
        Binding("up", "previous_hit", "Предыдущее", show=False),
        Binding("enter", "choose", "Перейти", show=False),
    ]

    DEFAULT_CSS = """
    SearchScreen {
        align: center middle;
        background: $background 60%;
    }
    SearchScreen > #search-box {
        width: 90%;
        max-width: 110;
        height: 70%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    SearchScreen #search-input {
        margin-bottom: 1;
    }
    SearchScreen #search-results {
        height: 1fr;
        background: $surface;
    }
    SearchScreen #search-hint {
        height: 1;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        searcher: Callable[[str], list[SearchHit]],
        *,
        initial: str = "",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.searcher = searcher
        self.initial = initial
        self.hits: list[SearchHit] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="search-box"):
            yield Input(value=self.initial, placeholder="Искать по чату и истории команд…", id="search-input")
            yield OptionList(id="search-results")
            yield Static(
                "↑↓ выбрать · Enter перейти · Esc закрыть · n/N — после перехода",
                id="search-hint",
            )

    def on_mount(self) -> None:
        self._refresh(self.initial)
        self.query_one("#search-input", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "search-input":
            return
        self._refresh(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.action_choose()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._choose_index(event.option_index)

    def action_next_hit(self) -> None:
        self._move(1)

    def action_previous_hit(self) -> None:
        self._move(-1)

    def action_choose(self) -> None:
        results = self.query_one("#search-results", OptionList)
        self._choose_index(results.highlighted or 0)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _move(self, delta: int) -> None:
        if not self.hits:
            return
        results = self.query_one("#search-results", OptionList)
        current = results.highlighted or 0
        results.highlighted = max(0, min(len(self.hits) - 1, current + delta))

    def _choose_index(self, index: int | None) -> None:
        if index is None or not (0 <= index < len(self.hits)):
            return
        self.dismiss(self.hits[index])

    def _refresh(self, query: str) -> None:
        results = self.query_one("#search-results", OptionList)
        results.clear_options()
        self.hits = self.searcher(query) if query.strip() else []
        if not query.strip():
            self.query_one("#search-hint", Static).update("Введите запрос.")
            return
        if not self.hits:
            self.query_one("#search-hint", Static).update("Ничего не найдено.")
            return
        for hit in self.hits:
            results.add_option(Option(Text(f"[{hit.kind}] {hit.snippet}"), id=f"{hit.index}"))
        results.highlighted = 0
        self.query_one("#search-hint", Static).update(
            f"Найдено: {len(self.hits)} · ↑↓ · Enter · Esc"
        )
