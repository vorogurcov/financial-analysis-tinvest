"""Modal bottom line: chat, experiment, portfolio, active run, output mode, theme."""

from __future__ import annotations

from typing import Any

from textual.widgets import Static

from tinvest.tui.design.text import duration_between, status_label


class StatusLine(Static):
    can_focus = False
    DEFAULT_CSS = """
    StatusLine {
        height: 1;
        padding: 0 1;
        background: $panel;
        color: $text-muted;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)

    def set_state(
        self,
        *,
        chat: str,
        experiment: str,
        portfolio: str = "",
        run: Any = None,
        queued: int = 0,
        background: str | None = None,
        output_mode: str,
        theme: str,
        cancelling: bool = False,
        new_entries: bool = False,
    ) -> None:
        parts = [chat, experiment, portfolio]
        if run is not None:
            if cancelling:
                parts.append("останавливаю…")
            else:
                label = status_label(getattr(run, "status", None))
                if getattr(run, "started_at", None) is not None and not getattr(
                    run, "finished_at", None
                ):
                    label = f"{label} {duration_between(run.started_at, None)}"
                parts.append(label)
        if queued:
            parts.append(f"+{queued} в очереди")
        if background:
            parts.append(background)
        parts.extend([output_mode, theme])
        text = " · ".join(part for part in parts if part)
        if new_entries:
            text += " · ↓ новые"
        self.update(text)
