"""Named research sessions ("chats") persisted next to the runs.

A chat is the transcript plus the context (experiment, sample, parameters) that
further ``/run`` commands inherit. Runs themselves stay in the run store; a chat
entry only keeps the id, so a deleted run degrades to a placeholder instead of a
broken feed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from tinvest.common.jsonio import atomic_write_json, read_json
from tinvest.runs.models import iso, parse_dt, utc_now

logger = logging.getLogger(__name__)

#: Kinds rendered by the transcript. ``table`` carries ``data["rows"]``.
ENTRY_KINDS = frozenset(
    {"command", "note", "info", "warn", "error", "experiment", "run", "table", "link"}
)


@dataclass(frozen=True)
class ChatEntry:
    kind: str
    ts: str
    text: str | None = None
    run_id: str | None = None
    mode: str | None = None
    #: Structured payload: experiment id/params, table rows, chart flags.
    data: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "kind": self.kind,
            "ts": self.ts,
            "text": self.text,
            "run_id": self.run_id,
            "mode": self.mode,
        }
        if self.data is not None:
            payload["data"] = self.data
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ChatEntry":
        kind = str(data.get("kind") or "info")
        if kind not in ENTRY_KINDS:
            kind = "info"
        payload = data.get("data")
        return cls(
            kind=kind,
            ts=str(data.get("ts") or iso(utc_now()) or ""),
            text=data.get("text"),
            run_id=data.get("run_id"),
            mode=data.get("mode"),
            data=dict(payload) if isinstance(payload, dict) else None,
        )


#: System notice older builds appended on every chat switch. It is dropped on
#: load so reopening a session does not replay the noise in the feed or search.
_LEGACY_SWITCH_NOTICE = "Открыт чат "


def _is_legacy_switch_notice(entry: ChatEntry) -> bool:
    return entry.kind == "info" and (entry.text or "").startswith(_LEGACY_SWITCH_NOTICE)


def _optional_str(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


@dataclass
class Chat:
    id: str
    name: str
    created_at: datetime
    updated_at: datetime
    experiment_id: str = "distribution"
    #: The portfolio a run from this chat uses; ``None`` means "default".
    portfolio_id: str | None = None
    sample: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    entries: list[ChatEntry] = field(default_factory=list)
    command_history: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "id": self.id,
            "name": self.name,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "experiment_id": self.experiment_id,
            "portfolio_id": self.portfolio_id,
            "sample": self.sample,
            "params": self.params,
            "entries": [entry.to_dict() for entry in self.entries],
            "command_history": self.command_history,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Chat":
        entries = [
            entry
            for entry in (
                ChatEntry.from_dict(item)
                for item in data.get("entries") or []
                if isinstance(item, dict)
            )
            if not _is_legacy_switch_notice(entry)
        ]
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or "chat"),
            created_at=parse_dt(data.get("created_at")) or utc_now(),
            updated_at=parse_dt(data.get("updated_at")) or utc_now(),
            experiment_id=str(data.get("experiment_id") or "distribution"),
            portfolio_id=_optional_str(data.get("portfolio_id")),
            sample=dict(data.get("sample") or {}),
            params=dict(data.get("params") or {}),
            entries=entries,
            command_history=[str(item) for item in data.get("command_history") or []],
        )


class ChatStore:
    """One JSON file per chat: ``<state_dir>/chats/<uuid>.json``."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            # A read-only state dir must not stop the app from opening: the feed
            # still works in memory and every write is reported on the event line.
            logger.warning("Chat directory is not writable: %s", self.root, exc_info=True)

    def _path(self, chat_id: str) -> Path:
        safe = "".join(char for char in chat_id if char.isalnum() or char in "-_")
        return self.root / f"{safe}.json"

    def list(self) -> list[Chat]:
        chats: list[Chat] = []
        try:
            paths = sorted(self.root.glob("*.json"))
        except OSError:
            logger.warning("Could not list chats in %s", self.root, exc_info=True)
            return []
        for path in paths:
            payload = read_json(path)
            if not isinstance(payload, dict) or "id" not in payload:
                continue
            try:
                chats.append(Chat.from_dict(payload))
            except (KeyError, TypeError, ValueError):
                continue
        chats.sort(key=lambda chat: chat.updated_at, reverse=True)
        return chats

    def load(self, chat_id: str) -> Chat | None:
        payload = read_json(self._path(chat_id))
        if not isinstance(payload, dict) or "id" not in payload:
            return None
        try:
            return Chat.from_dict(payload)
        except (KeyError, TypeError, ValueError):
            return None

    def save(self, chat: Chat) -> None:
        atomic_write_json(self._path(chat.id), chat.to_dict())

    def delete(self, chat_id: str) -> bool:
        path = self._path(chat_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            logger.warning("Could not delete chat file %s", path, exc_info=True)
            return False
        return True

    def last(self) -> Chat | None:
        chats = self.list()
        return chats[0] if chats else None


class ChatController:
    """The open chat plus persistence and naming rules."""

    def __init__(self, store: ChatStore, *, on_change=None) -> None:
        self.store = store
        self.current: Chat | None = None
        self._on_change = on_change

    def open_last(self, *, chat_id: str | None = None) -> Chat:
        if chat_id:
            loaded = self.store.load(chat_id)
            if loaded is not None:
                return self._set_current(loaded)
        last = self.store.last()
        if last is not None:
            return self._set_current(last)
        return self.create("main")

    def create(self, name: str | None = None) -> Chat:
        chat_name = (name or "").strip() or self._next_name()
        now = utc_now()
        chat = Chat(
            id=str(uuid4()),
            name=chat_name,
            created_at=now,
            updated_at=now,
        )
        self._save(chat)
        return self._set_current(chat)

    def switch(self, chat_id: str) -> Chat | None:
        loaded = self.store.load(chat_id)
        if loaded is None:
            return None
        return self._set_current(loaded)

    def rename(self, name: str) -> bool:
        if self.current is None:
            return False
        return self.rename_chat(self.current.id, name)

    def name_of(self, chat_id: str | None) -> str | None:
        """Chat name for notifications; ``None`` when the chat is gone."""
        if not chat_id:
            return None
        if self.current is not None and self.current.id == chat_id:
            return self.current.name
        chat = self.store.load(chat_id)
        return chat.name if chat is not None else None

    def rename_chat(self, chat_id: str, name: str) -> bool:
        cleaned = name.strip()
        if not cleaned:
            return False
        if self.current is not None and self.current.id == chat_id:
            chat = self.current
        else:
            chat = self.store.load(chat_id)
        if chat is None:
            return False
        chat.name = cleaned
        chat.updated_at = utc_now()
        if self.current is not None and chat.id == self.current.id:
            self._persist()
        else:
            self._save(chat)
        return True

    def delete(self, chat_id: str) -> bool:
        if self.current is not None and self.current.id == chat_id:
            return False
        return self.store.delete(chat_id)

    def add(self, entry: ChatEntry) -> ChatEntry:
        if self.current is None:
            raise RuntimeError("No chat is open")
        self.current.entries.append(entry)
        self.current.updated_at = utc_now()
        self._persist()
        return entry

    def _load_for_update(self, chat_id: str) -> Chat | None:
        if self.current is not None and self.current.id == chat_id:
            return self.current
        return self.store.load(chat_id)

    def add_to(self, chat_id: str, entry: ChatEntry) -> bool:
        """Append an entry to the owning chat, open or closed."""
        if not chat_id:
            return False
        chat = self._load_for_update(chat_id)
        if chat is None:
            return False
        chat.entries.append(entry)
        chat.updated_at = utc_now()
        if self.current is not None and chat.id == self.current.id:
            self._persist()
        else:
            self._save(chat)
        return True

    def ensure_link_entry(self, chat_id: str, run: Any) -> bool:
        """Idempotently add the results-folder link entry for one finished run.

        The source of truth is ``run.artifacts``: only the latest ``real_charts``
        artifact with ``status`` written/partial and non-empty ``files`` creates
        a link. The entry belongs to the run owner chat, not the currently open
        one, and is persisted even when that chat is closed.
        """
        if not chat_id:
            return False
        artifacts = list(getattr(run, "artifacts", None) or [])
        artifact: dict[str, Any] | None = None
        for item in reversed(artifacts):
            if isinstance(item, dict) and item.get("kind") == "real_charts":
                artifact = item
                break
        if artifact is None or artifact.get("status") not in {"written", "partial"}:
            return False
        files = [str(name) for name in (artifact.get("files") or []) if name]
        path = str(artifact.get("path") or "").strip()
        if not files or not path:
            return False
        chat = self._load_for_update(chat_id)
        if chat is None:
            return False
        if any(entry.kind == "link" and entry.run_id == run.id for entry in chat.entries):
            return False
        entry = ChatEntry(
            kind="link",
            ts=iso(utc_now()) or "",
            run_id=run.id,
            text=f"Графики сохранены: {len(files)} PNG",
            data={"path": path, "files": files},
        )
        chat.entries.append(entry)
        chat.updated_at = utc_now()
        if self.current is not None and chat.id == self.current.id:
            self._persist()
        else:
            self._save(chat)
        return True

    def remember_command(self, line: str) -> None:
        if self.current is None:
            return
        history = self.current.command_history
        if not history or history[-1] != line:
            history.append(line)
        # Commands only: bound the history like a shell, not the transcript.
        if len(history) > 500:
            del history[: len(history) - 500]
        self._persist()

    def touch(self) -> None:
        if self.current is None:
            return
        self.current.updated_at = utc_now()
        self._persist()

    def flush(self) -> None:
        self._persist()

    def _persist(self) -> None:
        if self.current is None:
            return
        # Atomic write of a small JSON document after every mutation. A chat is
        # tiny; correctness (entry survives a crash) beats batching here.
        self._save(self.current)
        if self._on_change is not None:
            self._on_change(self.current)

    def _save(self, chat: Chat) -> None:
        try:
            self.store.save(chat)
        except OSError:
            logger.warning("Could not persist chat %s", chat.id, exc_info=True)

    def _set_current(self, chat: Chat) -> Chat:
        self.current = chat
        if self._on_change is not None:
            self._on_change(chat)
        return chat

    def _next_name(self) -> str:
        existing = {chat.name for chat in self.store.list()}
        index = 1
        while f"chat-{index}" in existing:
            index += 1
        return f"chat-{index}"
