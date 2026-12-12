"""Text vocabulary for the transcript: icons, labels, durations, hints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from tinvest.runs.models import (
    CANCELED,
    DONE,
    ERROR,
    LIVE_MODE,
    PREPARING_SAMPLE,
    QUEUED,
    RUNNING,
)

STATUS_LABELS = {
    QUEUED: "в очереди",
    PREPARING_SAMPLE: "сборка выборки",
    RUNNING: "расчёт",
    DONE: "готово",
    ERROR: "ошибка",
    CANCELED: "отменено",
}

MODE_LABELS = {"live": "LIVE", "demo": "DEMO"}


class Glyphs:
    """Unicode/ASCII glyph set; instantiate once per app."""

    def __init__(self, *, unicode: bool = True) -> None:
        self.unicode = unicode
        self.prompt = "❯" if unicode else ">"
        self.info = "ℹ" if unicode else "i"
        self.warn = "⚠" if unicode else "!"
        self.error = "✗" if unicode else "x"
        self.ok = "✓" if unicode else "+"
        self.bullet = "•" if unicode else "*"
        self.spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if unicode else "|/-\\"
        self.arrow = "↓" if unicode else "v"
        self.dot = "·" if unicode else "-"
        self.divider_char = "─" if unicode else "-"


def icon(kind: str, *, unicode: bool = True) -> str:
    glyphs = Glyphs(unicode=unicode)
    return {
        "info": glyphs.info,
        "warn": glyphs.warn,
        "error": glyphs.error,
        "ok": glyphs.ok,
        "note": glyphs.bullet,
        "command": glyphs.prompt,
    }.get(kind, glyphs.bullet)


def status_label(status: str | None) -> str:
    if status is None:
        return "—"
    return STATUS_LABELS.get(status, status)


def mode_label(mode: str | None) -> str:
    return MODE_LABELS.get(mode or LIVE_MODE, str(mode).upper())


def format_seconds(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def duration_between(start: datetime | None, end: datetime | None) -> str:
    if start is None:
        return "—"
    finish = end or datetime.now(start.tzinfo)
    return format_seconds((finish - start).total_seconds())


def clip(text: Any, width: int, *, placeholder: str = "…") -> str:
    value = str(text)
    if width <= 0 or len(value) <= width:
        return value
    if width <= len(placeholder):
        return value[:width]
    return value[: width - len(placeholder)] + placeholder


def short_id(run_id: str | None) -> str:
    return (run_id or "")[:8]


def hint_line(unicode: bool = True) -> str:
    glyphs = Glyphs(unicode=unicode)
    return (
        f"↑↓ история {glyphs.dot} Tab дополнить {glyphs.dot} Enter выполнить "
        f"{glyphs.dot} ← сессии {glyphs.dot} Esc закрыть {glyphs.dot} Ctrl+R поиск "
        f"{glyphs.dot} Ctrl+C отмена"
    )
