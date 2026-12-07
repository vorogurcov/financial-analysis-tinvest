"""Scrolling feed container.

Only this container scrolls. Entry widgets are not focusable, so the mouse wheel
over any of them scrolls the feed instead of being captured by a child.
"""

from __future__ import annotations

from typing import Any

from textual.containers import VerticalScroll
from textual.widget import Widget

from tinvest.tui.widgets.run_card import RunCard


class Transcript(VerticalScroll):
    """Vertical feed with "stay at the bottom if the user is at the bottom"."""

    can_focus = True
    DEFAULT_CSS = """
    Transcript {
        height: 1fr;
        padding: 0;
        scrollbar-size-vertical: 1;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._stick_to_bottom = True
        self._last_bottom = True

    @property
    def at_bottom(self) -> bool:
        if self.max_scroll_y <= 0:
            return True
        return self.is_vertical_scroll_end

    def note_user_scroll(self) -> None:
        """Remember whether the next append should follow the bottom."""
        self._stick_to_bottom = self.at_bottom

    async def append(self, widget: Widget) -> None:
        stick = self._stick_to_bottom and self.at_bottom
        await self.mount(widget)
        if stick:
            self.scroll_end(animate=False)

    async def rebuild(self, widgets: list[Widget]) -> None:
        await self.remove_children()
        if widgets:
            await self.mount_all(widgets)
        self.scroll_end(animate=False)
        self._stick_to_bottom = True
        self._last_bottom = True
        self._last_bottom = True

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        """Keep the "new entries" indicator in sync with manual scrolling."""
        super().watch_scroll_y(old_value, new_value)
        at_bottom = self.at_bottom
        self._stick_to_bottom = at_bottom
        if at_bottom != self._last_bottom:
            self._last_bottom = at_bottom
            update = getattr(self.app, "on_transcript_scroll", None)
            if update is not None:
                update()

    def cards(self) -> list[RunCard]:
        return list(self.query(RunCard))

    def reflow(self) -> None:
        """Re-render width-dependent cards after a resize or a mode switch."""
        for card in self.cards():
            card.refresh_render()

    def scroll_to_entry(self, index: int) -> Widget | None:
        for child in self.children:
            if getattr(child, "entry_index", None) == index:
                child.scroll_visible(animate=False, top=True)
                return child
        return None
