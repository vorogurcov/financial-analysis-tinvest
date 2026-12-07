"""Generic modal list with a description column (themes and small choices)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from tinvest.tui.theme import is_ascii


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    description: str = ""


class ChoicePicker(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    DEFAULT_CSS = """
    ChoicePicker {
        align: center middle;
        background: $background 60%;
    }
    ChoicePicker > #choice-box {
        width: 80;
        max-width: 95%;
        height: auto;
        max-height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    ChoicePicker OptionList {
        height: auto;
        max-height: 12;
        background: $surface;
    }
    ChoicePicker #choice-description {
        height: auto;
        margin-top: 1;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        title: str,
        choices: list[Choice],
        *,
        current: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.title = title
        self.choices = choices
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="choice-box"):
            yield Static(Text(self.title), id="choice-title")
            yield OptionList(id="choice-options")
            yield Static("", id="choice-description")

    def on_mount(self) -> None:
        options = self.query_one("#choice-options", OptionList)
        highlighted = 0
        for index, choice in enumerate(self.choices):
            marker = ("● " if not is_ascii() else "* ") if choice.value == self.current else "  "
            options.add_option(Option(Text(marker + choice.label), id=choice.value))
            if choice.value == self.current:
                highlighted = index
        options.highlighted = highlighted
        options.focus()
        self._describe(options.highlighted)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        self._describe(event.option_index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(str(event.option.id) if event.option.id is not None else None)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _describe(self, index: int | None) -> None:
        if index is None or not (0 <= index < len(self.choices)):
            return
        choice = self.choices[index]
        self.query_one("#choice-description", Static).update(Text(choice.description))
