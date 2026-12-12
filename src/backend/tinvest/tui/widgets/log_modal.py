"""Session log in a modal (the transcript is not a log sink)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import RichLog


@dataclass(frozen=True)
class LogLine:
    """One buffered log line plus the level it was emitted at."""

    level: int
    text: str


def line_style(level: int) -> str:
    """Colour for a log level: red for errors, yellow for warnings."""
    if level >= logging.ERROR:
        return "red"
    if level >= logging.WARNING:
        return "yellow"
    return ""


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

    def __init__(self, lines: list[Any] | None = None, **kwargs: Any) -> None:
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
            log.write(render_line(line))

    def action_close(self) -> None:
        self.dismiss(None)


def render_line(line: LogLine | str) -> Text | str:
    """Style a buffered line; plain strings stay plain (older callers/tests)."""
    if not isinstance(line, LogLine):
        return line
    style = line_style(line.level)
    return Text(line.text, style=style) if style else line.text
