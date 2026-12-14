"""Persisted experiment run model.

The model is transport-agnostic: it is serialized by the file store today and
can be written to a transactional database or ClickHouse adapter later without
changing the API surface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 3

QUEUED = "queued"
PREPARING_SAMPLE = "preparing_sample"
RUNNING = "running"
DONE = "done"
ERROR = "error"
CANCELED = "canceled"

ACTIVE_STATUSES = frozenset({QUEUED, PREPARING_SAMPLE, RUNNING})
TERMINAL_STATUSES = frozenset({DONE, ERROR, CANCELED})

#: A run is either executed against real API data or on synthetic demo data.
LIVE_MODE = "live"
DEMO_MODE = "demo"
RUN_MODES = frozenset({LIVE_MODE, DEMO_MODE})


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _optional_str(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def json_safe(value: Any) -> Any:
    """Convert values that strict JSON cannot represent.

    Non-finite floats (NaN/Infinity) become ``None``: they are meaningless in
    a persisted result and would break ``jq`` and other strict JSON readers.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if hasattr(value, "item"):
        # numpy scalars survive dataclass serialization and are not JSON types.
        try:
            return json_safe(value.item())
        except (TypeError, ValueError):
            return value
    return value


@dataclass
class Run:
    """One experiment run and everything needed to reopen it later."""

    id: str
    experiment: str
    status: str
    created_at: datetime
    updated_at: datetime
    params: dict[str, Any] = field(default_factory=dict)
    sample: dict[str, Any] | None = None
    mode: str = LIVE_MODE
    #: Chat that owns the run. ``None`` for API-created runs, which are not
    #: shown in any session and never inherit a chat context.
    chat_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    sample_fingerprint: str | None = None
    sample_meta: dict[str, Any] | None = None
    git_branch: str | None = None
    git_commit: str | None = None
    git_dirty: bool | None = None
    owner_host: str | None = None
    owner_pid: int | None = None
    summary: dict[str, Any] | list[Any] | None = None
    charts: list[dict[str, Any]] = field(default_factory=list)
    message: str | None = None
    error: str | None = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    #: Whether this run saves real Matplotlib PNG charts on disk.
    save_charts: bool = True
    #: Snapshot of the chat name at enqueue time; folder naming only, never changes.
    session_name: str | None = None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "experiment": self.experiment,
            "status": self.status,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "started_at": iso(self.started_at),
            "finished_at": iso(self.finished_at),
            "params": self.params,
            "sample": self.sample,
            "mode": self.mode,
            "chat_id": self.chat_id,
            "sample_fingerprint": self.sample_fingerprint,
            "sample_meta": self.sample_meta,
            "git_branch": self.git_branch,
            "git_commit": self.git_commit,
            "git_dirty": self.git_dirty,
            "owner_host": self.owner_host,
            "owner_pid": self.owner_pid,
            "summary": self.summary,
            "charts": self.charts,
            "message": self.message,
            "error": self.error,
            "artifacts": self.artifacts,
            "save_charts": self.save_charts,
            "session_name": self.session_name,
        }
        return json_safe(payload)

    def to_summary_dict(self) -> dict[str, Any]:
        """History row without the heavy result payload."""
        payload = self.to_dict()
        payload.pop("charts", None)
        payload.pop("summary", None)
        payload["has_result"] = self.summary is not None or bool(self.charts)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Run":
        return cls(
            id=str(data["id"]),
            experiment=str(data.get("experiment", "")),
            status=str(data.get("status", QUEUED)),
            created_at=parse_dt(data.get("created_at")) or utc_now(),
            updated_at=parse_dt(data.get("updated_at")) or utc_now(),
            params=dict(data.get("params") or {}),
            sample=dict(data["sample"]) if isinstance(data.get("sample"), dict) else None,
            # Older run.json files predate demo/live separation.
            mode=str(data.get("mode") or LIVE_MODE),
            # Older run.json files predate chat ownership; such runs stay
            # unowned and are ignored by the sessions screen.
            chat_id=_optional_str(data.get("chat_id")),
            started_at=parse_dt(data.get("started_at")),
            finished_at=parse_dt(data.get("finished_at")),
            sample_fingerprint=data.get("sample_fingerprint"),
            sample_meta=dict(data["sample_meta"]) if isinstance(data.get("sample_meta"), dict) else None,
            git_branch=data.get("git_branch"),
            git_commit=data.get("git_commit"),
            git_dirty=data.get("git_dirty"),
            owner_host=data.get("owner_host"),
            owner_pid=int(data["owner_pid"]) if data.get("owner_pid") is not None else None,
            summary=data.get("summary"),
            charts=list(data.get("charts") or []),
            message=data.get("message"),
            error=data.get("error"),
            artifacts=list(data.get("artifacts") or []),
            save_charts=(
                True
                if data.get("save_charts") is None
                else bool(data.get("save_charts"))
            ),
            session_name=_optional_str(data.get("session_name")),
        )
