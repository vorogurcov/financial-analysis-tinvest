"""Settings modal: output mode and theme."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Select, Static

from tinvest.tui.settings import OUTPUT_MODES
from tinvest.tui.theme import THEME_ALIASES, theme_choices


@dataclass(frozen=True)
class SettingsResult:
    output_mode: str
    theme: str


class SettingsScreen(ModalScreen[SettingsResult | None]):
    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    DEFAULT_CSS = """
    SettingsScreen {
        align: center middle;
        background: $background 60%;
    }
    SettingsScreen > #settings-box {
        width: 70;
        max-width: 95%;
        height: auto;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    SettingsScreen .settings-label {
        margin-top: 1;
        color: $text-muted;
    }
    SettingsScreen Select {
        margin-bottom: 1;
    }
    SettingsScreen #settings-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    SettingsScreen Button {
        margin-left: 1;
    }
    """

    def __init__(self, *, output_mode: str, theme: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.current_output_mode = output_mode
        self.current_theme = theme

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-box"):
            yield Static("Режим вывода", classes="settings-label")
            yield Select(
                [
                    ("data — только данные и сводка", "data"),
                    ("charts — данные и графики", "charts"),
                ],
                value=self.current_output_mode if self.current_output_mode in OUTPUT_MODES else "data",
                allow_blank=False,
                id="settings-output",
            )
            yield Static("Тема", classes="settings-label")
            yield Select(
                [(self._theme_label(name), name) for name in theme_choices()],
                value=self._theme_value(),
                allow_blank=False,
                id="settings-theme",
            )
            with Horizontal(id="settings-buttons"):
                yield Button("Сохранить", id="settings-save", variant="primary")
                yield Button("Отмена", id="settings-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "settings-cancel":
            self.dismiss(None)
            return
        output = str(self.query_one("#settings-output", Select).value)
        theme = str(self.query_one("#settings-theme", Select).value)
        self.dismiss(SettingsResult(output_mode=output, theme=theme))

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _theme_value(self) -> str:
        if self.current_theme in theme_choices():
            return self.current_theme
        return "textual-dark"

    def _theme_label(self, name: str) -> str:
        for alias, target in THEME_ALIASES.items():
            if target == name:
                return f"{name} (по умолчанию {alias})" if name == "textual-dark" else name
        return name
