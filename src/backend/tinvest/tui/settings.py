"""Persisted TUI preferences.

Settings live next to the chats and runs (``<state_dir>/tui.json``) so a single
``--runs-dir`` flag moves the whole local state. They are read once on start
and written on every change; the file is small enough that batching is not
worth the risk of losing a theme choice.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tinvest.common.jsonio import atomic_write_json, read_json

OUTPUT_MODES = ("data", "charts")


@dataclass
class TuiSettings:
    theme: str = "dark"
    output_mode: str = "data"
    last_chat_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "output_mode": self.output_mode,
            "last_chat_id": self.last_chat_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TuiSettings":
        output_mode = str(data.get("output_mode") or "data")
        if output_mode not in OUTPUT_MODES:
            output_mode = "data"
        theme = str(data.get("theme") or "dark")
        last_chat_id = data.get("last_chat_id")
        return cls(
            theme=theme,
            output_mode=output_mode,
            last_chat_id=str(last_chat_id) if last_chat_id else None,
        )


class SettingsStore:
    """Load/save :class:`TuiSettings` in the TUI state directory."""

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / "tui.json"

    def load(self) -> TuiSettings:
        payload = read_json(self.path)
        if not isinstance(payload, dict):
            return TuiSettings()
        return TuiSettings.from_dict(payload)

    def save(self, settings: TuiSettings) -> None:
        atomic_write_json(self.path, settings.to_dict())
