"""Settings screen in the dsh-TUI line style: arrows change, changes are saved.

There are no Save/Cancel buttons: every change is applied and persisted at
once, ``Esc`` only closes the screen. The module and class names are part of
the test/import surface and must not change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from tinvest.tui.commands.completion import OUTPUT_MODES as OUTPUT_MODE_SPECS
from tinvest.tui.design.text import Glyphs
from tinvest.tui.settings import OUTPUT_MODES
from tinvest.tui.theme import THEME_CHOICES, display_theme, is_ascii, normalize_theme

_LABEL_WIDTH = 38


@dataclass(frozen=True)
class SettingsRow:
    key: str
    label: str
    description: str
    options: tuple[str, ...]
    current: Callable[[], str]
    apply: Callable[[str], None]


class SettingsScreen(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", "Закрыть"),
        Binding("up", "focus_previous", "", show=False),
        Binding("down", "focus_next", "", show=False),
        Binding("left", "cycle(-1)", "", show=False),
        Binding("right", "cycle(1)", "", show=False),
        Binding("enter", "cycle(1)", "", show=False),
    ]

    DEFAULT_CSS = """
    SettingsScreen {
        align: center middle;
        background: $background 60%;
    }
    SettingsScreen > #settings-box {
        width: 70;
        max-width: 95%;
        height: auto;
        max-height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    SettingsScreen #settings-body {
        height: auto;
    }
    """

    def __init__(
        self,
        *,
        output_mode: str,
        theme: str,
        focus: str = "output",
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        # Snapshot only for the first paint; the app remains the source of truth.
        self.current_output_mode = output_mode
        self.current_theme = theme
        self._index = 0 if focus != "theme" else 1

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-box"):
            yield Static("", id="settings-body")

    def on_mount(self) -> None:
        self.query_one("#settings-box").border_title = "Настройки"
        rows = self._rows()
        self._index = min(self._index, len(rows) - 1)
        self._refresh()

    # ------------------------------------------------------------------
    # actions

    def action_close(self) -> None:
        self.dismiss(None)

    def action_focus_next(self) -> None:
        self._move(1)

    def action_focus_previous(self) -> None:
        self._move(-1)

    def action_cycle(self, direction: int) -> None:
        rows = self._rows()
        if not rows:
            return
        row = rows[self._index]
        options = row.options
        try:
            index = options.index(row.current())
        except ValueError:
            index = 0
        step = int(direction)
        row.apply(options[(index + step) % len(options)])
        self._refresh()

    def _move(self, step: int) -> None:
        rows = self._rows()
        if not rows:
            return
        self._index = (self._index + step) % len(rows)
        self._refresh()

    # ------------------------------------------------------------------
    # rows and rendering

    def _rows(self) -> list[SettingsRow]:
        app = self.app
        mode = self._mode()
        return [
            SettingsRow(
                key="output",
                label="Режим вывода",
                description=self._mode_description(mode),
                options=self._mode_options(),
                current=self._mode,
                apply=lambda value: getattr(app, "set_output_mode_now")(value),
            ),
            SettingsRow(
                key="theme",
                label="Тема",
                description="Нативная тема Textual",
                options=self._theme_options(),
                current=self._theme_name,
                apply=lambda value: getattr(app, "set_theme_now")(value),
            ),
        ]

    def _mode(self) -> str:
        mode = str(getattr(self.app, "settings").output_mode)
        return mode if mode in OUTPUT_MODES else OUTPUT_MODES[0]

    def _mode_options(self) -> tuple[str, ...]:
        return tuple(name for name, _description in OUTPUT_MODE_SPECS)

    def _mode_description(self, mode: str) -> str:
        return dict(OUTPUT_MODE_SPECS).get(mode, "")

    def _theme_name(self) -> str:
        theme = self.current_theme
        try:
            theme = str(self.app.theme)
        except Exception:  # noqa: BLE001 — before the screen is mounted
            pass
        return display_theme(theme)

    def _theme_options(self) -> tuple[str, ...]:
        options = list(THEME_CHOICES)
        normalized = {normalize_theme(name) for name in options}
        current = self._theme_name()
        if normalize_theme(current) not in normalized:
            options.insert(0, current)
        return tuple(options)

    def _refresh(self) -> None:
        glyphs = Glyphs(unicode=not is_ascii())
        rows = self._rows()
        text = Text()
        for index, row in enumerate(rows):
            if index:
                text.append("\n\n")
            marker = f"{glyphs.prompt} " if index == self._index else "  "
            text.append(marker, style="bold cyan")
            text.append(row.label.ljust(_LABEL_WIDTH), style="bold")
            text.append(row.current())
            text.append("\n  " + row.description, style="dim")
        text.append("\n\n")
        text.append("↑↓ навигация · ←→ сменить · Esc закрыть", style="dim")
        self.query_one("#settings-body", Static).update(text)
