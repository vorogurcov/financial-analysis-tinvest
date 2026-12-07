"""Building chat entries and the text index used by ``Ctrl+R`` search."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from tinvest.catalog import get_experiment
from tinvest.runs.models import Run, iso, utc_now
from tinvest.tui.chats import Chat, ChatEntry


def now_ts() -> str:
    return iso(utc_now()) or ""


def command_entry(line: str) -> ChatEntry:
    return ChatEntry(kind="command", ts=now_ts(), text=line)


def note_entry(text: str) -> ChatEntry:
    return ChatEntry(kind="note", ts=now_ts(), text=text)


def message_entry(kind: str, text: str) -> ChatEntry:
    return ChatEntry(kind=kind, ts=now_ts(), text=text)


def table_entry(title: str, rows: list[list[str]], *, headers: tuple[str, ...] | None = None) -> ChatEntry:
    return ChatEntry(
        kind="table",
        ts=now_ts(),
        text=title,
        data={"title": title, "rows": rows, "headers": list(headers or ())},
    )


def experiment_entry(experiment_id: str, params: dict[str, Any] | None = None) -> ChatEntry:
    experiment = get_experiment(experiment_id) or {}
    text = str(experiment.get("description") or "")
    return ChatEntry(
        kind="experiment",
        ts=now_ts(),
        text=text,
        data={
            "experiment": experiment_id,
            "title": str(experiment.get("title") or experiment_id),
            "description": text,
            "params": dict(params or {}),
        },
    )


def run_entry(run_id: str, mode: str | None) -> ChatEntry:
    return ChatEntry(kind="run", ts=now_ts(), run_id=run_id, mode=mode)


@dataclass(frozen=True)
class SearchHit:
    index: int
    kind: str
    snippet: str


def entry_text(entry: ChatEntry, run: Run | None = None) -> str:
    parts: list[str] = [entry.kind]
    if entry.text:
        parts.append(entry.text)
    data = entry.data or {}
    for key in ("experiment", "title", "description"):
        if data.get(key):
            parts.append(str(data[key]))
    if data.get("params"):
        parts.append(json.dumps(data["params"], ensure_ascii=False, default=str))
    if data.get("rows"):
        parts.append(" ".join(" ".join(str(cell) for cell in row) for row in data["rows"]))
    if entry.run_id:
        parts.append(entry.run_id)
        if run is not None:
            parts.append(run.experiment)
            experiment = get_experiment(run.experiment)
            if experiment is not None:
                parts.append(str(experiment.get("title") or ""))
                parts.append(str(experiment.get("description") or ""))
            parts.append(run.status)
            if run.summary is not None:
                parts.append(json.dumps(run.summary, ensure_ascii=False, default=str))
            for chart in run.charts:
                parts.append(str(chart.get("title") or chart.get("id") or ""))
    return "\n".join(part for part in parts if part)


def search_entries(
    chat: Chat,
    query: str,
    *,
    runs: dict[str, Run] | None = None,
) -> list[SearchHit]:
    """Case-insensitive search over entry text and known run summaries."""
    needle = query.strip().lower()
    if not needle:
        return []
    known = runs or {}
    hits: list[SearchHit] = []
    for index, entry in enumerate(chat.entries):
        text = entry_text(entry, known.get(entry.run_id or ""))
        position = text.lower().find(needle)
        if position < 0:
            continue
        snippet = text[max(0, position - 30) : position + len(needle) + 50].replace("\n", " ")
        hits.append(SearchHit(index=index, kind=entry.kind, snippet=snippet.strip()))
    for index, command in enumerate(chat.command_history):
        position = command.lower().find(needle)
        if position >= 0:
            hits.append(SearchHit(index=-1 - index, kind="history", snippet=command.strip()))
    return hits
