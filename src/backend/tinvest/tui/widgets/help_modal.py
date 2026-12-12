"""Scrollable command and key reference."""

from __future__ import annotations

from typing import Any

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from tinvest.tui.commands.registry import help_groups

KEY_ROWS: tuple[tuple[str, str], ...] = (
    ("Enter", "выполнить команду, добавить заметку, подтвердить"),
    ("Tab", "дополнить команду или аргумент"),
    ("↑ / ↓", "палитра; при пустом вводе — история команд"),
    ("←", "экран сессий (при пустом composer)"),
    ("→", "в экране сессий — открыть выбранную"),
    ("← / →", "в настройках — сменить значение"),
    ("Esc", "закрыть панель, палитру, очистить ввод"),
    ("Ctrl+R", "поиск по чату и истории команд"),
    ("Ctrl+C", "копировать выделенное; иначе отменить прогон / очистить ввод / выйти"),
    ("Ctrl+Q", "выход"),
    ("Ctrl+L", "перерисовать экран"),
    ("Ctrl+O", "лог"),
    ("PgUp / PgDn", "постраничная прокрутка"),
    ("F1 / ?", "эта справка"),
    ("колесо мыши", "прокрутка ленты и списков"),
)


def help_renderable() -> Group:
    parts: list[Any] = [
        Text("Команды", style="bold"),
    ]
    for title, commands in help_groups():
        table = Table(show_header=False, box=None, expand=True, padding=(0, 1))
        table.add_column("Команда", style="bold", no_wrap=True)
        table.add_column("Описание", style="dim")
        for command in commands:
            table.add_row(command.display_usage, command.description)
        parts.append(Text(title, style="bold cyan"))
        parts.append(table)
    keys = Table(show_header=False, box=None, expand=True, padding=(0, 1))
    keys.add_column("Клавиша", style="bold", no_wrap=True)
    keys.add_column("Действие", style="dim")
    for key, action in KEY_ROWS:
        keys.add_row(key, action)
    parts.append(Text("Клавиши", style="bold"))
    parts.append(keys)
    parts.append(
        Text(
            "Строка без «/» — заметка в журнал, а не команда. "
            "Esc не отменяет прогон: для этого Ctrl+C или /stop.",
            style="dim",
        )
    )
    return Group(*parts)


class HelpScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Закрыть"),
        Binding("f1", "close", "Закрыть", show=False),
        Binding("?", "close", "Закрыть", show=False),
    ]

    DEFAULT_CSS = """
    HelpScreen {
        align: center middle;
        background: $background 60%;
    }
    HelpScreen > #help-box {
        width: 90%;
        max-width: 110;
        height: 85%;
        border: thick $accent;
        background: $surface;
    }
    HelpScreen #help-body {
        height: 1fr;
        padding: 0 1;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box"):
            with VerticalScroll(id="help-body"):
                yield Static(help_renderable(), id="help-content")

    def action_close(self) -> None:
        self.dismiss(None)
