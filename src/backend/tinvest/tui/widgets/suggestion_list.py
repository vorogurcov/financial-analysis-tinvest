"""Five-line suggestion overlay used by the palette and pickers.

Right column is always a description, so commands, experiments and themes all
render in the same shape.
"""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.widgets import Static

from tinvest.tui.commands.completion import Suggestion
from tinvest.tui.design.text import clip

MAX_VISIBLE = 5


class SuggestionList(Static):
    """A compact, non-focusable list; keyboard navigation lives in the host."""

    can_focus = False
    DEFAULT_CSS = """
    SuggestionList {
        height: auto;
        max-height: 7;
        padding: 0 1;
        background: $panel;
        color: $text;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self.items: list[Suggestion] = []
        self.index = 0
        self.display = False

    # ------------------------------------------------------------------
    # public API

    def set_items(self, items: list[Suggestion], *, reset: bool = True) -> None:
        self.items = list(items)
        if reset:
            self.index = 0
        self.index = max(0, min(self.index, len(self.items) - 1)) if self.items else 0
        self.display = bool(self.items)
        self._refresh()

    def clear(self) -> None:
        self.items = []
        self.index = 0
        self.display = False

    @property
    def visible(self) -> bool:
        return bool(self.items) and self.display

    def move(self, delta: int) -> None:
        if not self.items:
            return
        self.index = (self.index + delta) % len(self.items)
        self._refresh()

    def select(self, index: int) -> None:
        """Highlight a row without accepting it."""
        if not self.items:
            return
        self.index = max(0, min(index, len(self.items) - 1))
        self._refresh()

    def current(self) -> Suggestion | None:
        if not self.items:
            return None
        return self.items[min(self.index, len(self.items) - 1)]

    # ------------------------------------------------------------------
    # rendering

    def on_resize(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        if not self.items:
            self.update("")
            return
        width = max(20, self.size.width or self.app.size.width - 4)
        visible = min(MAX_VISIBLE, len(self.items))
        start = max(0, min(self.index - visible // 2, len(self.items) - visible))
        lines: list[Text] = []
        for offset in range(visible):
            position = start + offset
            item = self.items[position]
            selected = position == self.index
            label = item.display()
            description = item.description
            marker = "▸ " if selected else "  "
            available = max(12, width - 3)
            if description and len(label) + len(description) + 2 > available:
                description = clip(description, max(0, available - len(label) - 2))
            padding = " " * max(1, available - len(label) - len(description))
            line = Text.assemble(
                (marker, "bold" if selected else "dim"),
                (label, "bold" if selected else ""),
                (padding, ""),
                (description, "dim"),
            )
            if selected:
                line.stylize("reverse")
            lines.append(line)
        self.update(Text("\n").join(lines))
