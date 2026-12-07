"""Experiment picker: the same five-line list the command palette uses."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from tinvest.tui.commands.completion import Suggestion
from tinvest.tui.widgets.suggestion_list import SuggestionList


class ExperimentPicker(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("up", "move(-1)", "Выше", show=False),
        Binding("down", "move(1)", "Ниже", show=False),
        Binding("enter", "choose", "Выбрать", show=False),
        *[
            Binding(str(number), f"pick({number - 1})", str(number), show=False)
            for number in range(1, 10)
        ],
    ]

    DEFAULT_CSS = """
    ExperimentPicker {
        align: center middle;
        background: $background 60%;
    }
    ExperimentPicker > #experiment-box {
        width: 100;
        max-width: 95%;
        height: auto;
        max-height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    ExperimentPicker #experiment-hint {
        height: auto;
        margin-bottom: 1;
        color: $text-muted;
    }
    ExperimentPicker SuggestionList {
        background: $surface;
    }
    """

    def __init__(
        self,
        experiments: list[dict[str, Any]],
        *,
        current_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.experiments = experiments
        self.current_id = current_id

    def compose(self) -> ComposeResult:
        with Vertical(id="experiment-box"):
            yield Static(
                "Выберите эксперимент · Enter — выбрать, /run запустит его",
                id="experiment-hint",
            )
            yield SuggestionList(id="experiment-options")

    def on_mount(self) -> None:
        items = [
            Suggestion(
                value=str(experiment["id"]),
                label=f"{experiment['id']} — {experiment.get('title') or experiment['id']}",
                description=(
                    ("текущий · " if experiment["id"] == self.current_id else "")
                    + str(experiment.get("description") or "")
                ),
                kind="experiment",
            )
            for experiment in self.experiments
        ]
        palette = self.query_one("#experiment-options", SuggestionList)
        palette.set_items(items)
        for index, experiment in enumerate(self.experiments):
            if experiment["id"] == self.current_id:
                palette.select(index)
                break

    def action_move(self, delta: int) -> None:
        self.query_one("#experiment-options", SuggestionList).move(delta)

    def action_choose(self) -> None:
        self._choose(self.query_one("#experiment-options", SuggestionList).current())

    def action_pick(self, index: int) -> None:
        palette = self.query_one("#experiment-options", SuggestionList)
        if 0 <= index < len(palette.items):
            palette.index = index
            self._choose(palette.current())

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _choose(self, suggestion: Suggestion | None) -> None:
        if suggestion is not None:
            self.dismiss(suggestion.value)
