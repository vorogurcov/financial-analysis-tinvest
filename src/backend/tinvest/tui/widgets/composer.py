"""Input with command history; the palette and completion are driven by the app."""

from __future__ import annotations

from typing import Any

from textual import events
from textual.widgets import Input


class Composer(Input):
    """A single-line command/note composer with shell-like history recall."""

    DEFAULT_CSS = """
    Composer {
        height: 3;
        border: tall $accent;
        padding: 0 1;
    }
    Composer:focus {
        border: tall $secondary;
    }
    """

    def __init__(
        self,
        *,
        placeholder: str = "",
        id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(placeholder=placeholder, id=id, **kwargs)
        self.command_history: list[str] = []
        self._history_index = 0
        self._draft = ""
        self._history_echo: str | None = None

    async def _on_key(self, event: events.Key) -> None:
        """Handle keys Textual drops for single-character app bindings.

        While a text input is focused, Textual does not activate plain-key app
        bindings. ``?`` (help on an empty composer) and quick palette digits are
        therefore intercepted here, before the character is inserted.
        """
        if event.is_printable and event.character:
            handler = getattr(self.app, "handle_composer_digit", None)
            if handler is not None and handler(event.character):
                event.stop()
                event.prevent_default()
                return
            if event.key == "question_mark" and not self.value:
                self.app.action_help()
                event.stop()
                event.prevent_default()
                return
        await super()._on_key(event)

    def set_history(self, lines: list[str]) -> None:
        self.command_history = list(lines)
        self._history_index = len(self.command_history)
        self._draft = ""
        self._history_echo = None

    def reset_history_cursor(self) -> None:
        self._history_index = len(self.command_history)
        self._draft = self.value
        self._history_echo = None

    def _apply_history_value(self, value: str) -> None:
        if value != self.value:
            self._history_echo = value
            self.value = value
        self.cursor_position = len(value)

    def consume_history_echo(self, value: str) -> bool:
        """Return True for the Input.Changed event caused by history recall."""
        if self._history_echo is not None and self._history_echo == value:
            self._history_echo = None
            return True
        return False

    def history_previous(self) -> bool:
        if not self.command_history:
            return False
        if self._history_index == len(self.command_history):
            self._draft = self.value
        if self._history_index > 0:
            self._history_index -= 1
            self._apply_history_value(self.command_history[self._history_index])
            return True
        return False

    def history_next(self) -> bool:
        if not self.command_history:
            return False
        if self._history_index < len(self.command_history) - 1:
            self._history_index += 1
            self._apply_history_value(self.command_history[self._history_index])
        elif self._history_index == len(self.command_history) - 1:
            self._history_index = len(self.command_history)
            self._apply_history_value(self._draft)
        else:
            return False
        return True
