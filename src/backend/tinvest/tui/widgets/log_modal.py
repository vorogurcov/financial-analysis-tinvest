"""Session log in a modal (the transcript is not a log sink)."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import RichLog


class LogScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Закрыть"),
        Binding("ctrl+o", "close", "Закрыть", show=False),
    ]

    DEFAULT_CSS = """
    LogScreen {
        align: center middle;
        background: $background 60%;
    }
    LogScreen > #log-box {
        width: 90%;
        height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 0 1;
    }
    LogScreen RichLog {
        height: 1fr;
    }
    """

    def __init__(self, lines: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.lines = list(lines or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="log-box"):
            yield RichLog(id="log-modal", wrap=True, markup=False, highlight=False)

    def on_mount(self) -> None:
        log = self.query_one("#log-modal", RichLog)
        if not self.lines:
            log.write("Лог пуст.")
        for line in self.lines:
            log.write(line)

    def action_close(self) -> None:
        self.dismiss(None)
