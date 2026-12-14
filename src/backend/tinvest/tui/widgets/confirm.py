"""Generic yes/no modal used by quit and chat deletion."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ConfirmScreen(ModalScreen[bool]):
    """Return ``True`` on confirm, ``False`` on cancel/escape."""

    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("n", "cancel", "Нет"),
        Binding("y", "confirm", "Да"),
    ]

    DEFAULT_CSS = """
    ConfirmScreen {
        align: center middle;
        background: $background 60%;
    }
    ConfirmScreen > #confirm-box {
        width: 60;
        max-width: 90%;
        height: auto;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    ConfirmScreen #confirm-message {
        height: auto;
        margin-bottom: 1;
    }
    ConfirmScreen #confirm-buttons {
        height: auto;
        align: right middle;
    }
    ConfirmScreen Button {
        margin-left: 1;
    }
    """

    def __init__(self, message: str, *, confirm_label: str = "Да", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.message = message
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Static(self.message, id="confirm-message")
            with Horizontal(id="confirm-buttons"):
                yield Button(self.confirm_label, id="confirm", variant="error")
                yield Button("Отмена", id="cancel", variant="default")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)
