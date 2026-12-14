"""Transcript entry widgets: commands, notes, messages, experiment cards, tables."""

from __future__ import annotations

from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from textual.widgets import Static

from tinvest.catalog import get_experiment
from tinvest.tui.chats import ChatEntry
from tinvest.tui.design.text import Glyphs
from tinvest.tui.theme import is_ascii

_ENTRY_STYLES = {
    "info": ("cyan", "info"),
    "warn": ("yellow", "warn"),
    "error": ("red", "error"),
    "note": ("", "bullet"),
}


class TranscriptEntry(Static):
    """One immutable feed row. Never focusable so the wheel reaches the scroll."""

    can_focus = False
    DEFAULT_CSS = """
    TranscriptEntry {
        height: auto;
        padding: 0 1;
        margin-bottom: 0;
    }
    TranscriptEntry.search-hit {
        background: $accent 25%;
    }
    """

    def __init__(
        self,
        renderable: RenderableType = "",
        *,
        entry_index: int | None = None,
        kind: str = "info",
        **kwargs: Any,
    ) -> None:
        super().__init__(renderable, **kwargs)
        self.entry_index = entry_index
        self.kind = kind


def glyphs() -> Glyphs:
    return Glyphs(unicode=not is_ascii())


def command_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    prompt = glyphs().prompt
    text = Text.assemble(
        (f"{prompt} ", "bold"),
        (entry.text or "", "bold"),
    )
    text.stylize("bold")
    return TranscriptEntry(text, entry_index=index, kind="command")


def note_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    return TranscriptEntry(Text(entry.text or "", style="dim"), entry_index=index, kind="note")


def message_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    style, glyph_key = _ENTRY_STYLES.get(entry.kind, ("", "bullet"))
    prefix = glyphs()
    glyph = {
        "info": prefix.info,
        "warn": prefix.warn,
        "error": prefix.error,
        "bullet": prefix.bullet,
    }[glyph_key]
    text = Text.assemble((f"{glyph} ", style), (entry.text or "", style))
    return TranscriptEntry(text, entry_index=index, kind=entry.kind)


def table_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    data = entry.data or {}
    table = Table(show_header=bool(data.get("headers")), box=None, expand=True, padding=(0, 1))
    headers = [str(item) for item in data.get("headers") or []]
    if headers:
        for header in headers:
            table.add_column(header)
    else:
        table.add_column("Параметр", style="dim", no_wrap=True)
        table.add_column("Значение", justify="right")
    for row in data.get("rows") or []:
        table.add_row(*(Text(str(cell)) for cell in row))
    if data.get("title"):
        table.title = str(data["title"])
    return TranscriptEntry(table, entry_index=index, kind="table")


def experiment_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    data = entry.data or {}
    experiment_id = str(data.get("experiment") or "")
    experiment = get_experiment(experiment_id) or {}
    title = str(data.get("title") or experiment.get("title") or experiment_id)
    description = str(data.get("description") or experiment.get("description") or entry.text or "")
    params = data.get("params") or {}
    lines: list[RenderableType] = [Text(description)]
    if params:
        rendered = " · ".join(f"{key}={value}" for key, value in params.items())
        lines.append(Text(f"Параметры: {rendered}", style="dim"))
    lines.append(
        Text(
            f"Эксперимент: {experiment_id}  ·  /params — изменить  ·  /run — запустить",
            style="dim",
        )
    )
    body = Group(*lines)
    border = "magenta"
    return TranscriptEntry(
        Panel(
            body,
            title=Text(title, style="bold"),
            border_style=border,
            padding=(0, 1),
            expand=True,
        ),
        entry_index=index,
        kind="experiment",
    )


class LinkEntry(TranscriptEntry):
    """A clickable results-folder link; click copies the folder path."""

    def __init__(
        self,
        renderable: RenderableType = "",
        *,
        path: str | None = None,
        entry_index: int | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(renderable, entry_index=entry_index, kind="link", **kwargs)
        self.path = path

    def on_click(self, event: Any) -> None:
        stop = getattr(event, "stop", None)
        if callable(stop):
            stop()
        if not self.path:
            return
        copier = getattr(self.app, "copy_results_path", None)
        if callable(copier):
            copier(self.path)


def link_widget(entry: ChatEntry, index: int | None = None) -> LinkEntry:
    data = entry.data or {}
    path = str(data.get("path") or "")
    files = list(data.get("files") or [])
    title = entry.text or f"Графики сохранены: {len(files)} PNG"
    text = Text()
    text.append("📁 ")
    text.append(title)
    if path:
        text.append("\n")
        text.append(path, style="underline cyan")
    return LinkEntry(text, path=path or None, entry_index=index)


def run_placeholder_widget(entry: ChatEntry, index: int | None = None) -> TranscriptEntry:
    run_id = (entry.run_id or "")[:8]
    text = Text.assemble(
        ("⚠ ", "yellow"),
        (f"Прогон #{run_id} не найден в истории (запись устарела).", "yellow"),
    )
    return TranscriptEntry(text, entry_index=index, kind="warn")
