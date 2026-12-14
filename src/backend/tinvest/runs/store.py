"""Run persistence ports and a file-backed implementation.

``RunStore`` is the seam for storage. ``FileRunStore`` writes one JSON file per
run, which is enough for a local research tool and keeps results readable
without a database. ``PostgresRunStore`` (``tinvest.runs.store_postgres``)
implements the same protocol on top of a single ``runs`` table and is selected
by ``tinvest.runs.store_factory``.

Large analytical tables are intentionally *not* part of this store: they will
go to ClickHouse through a separate table/result adapter, so the metadata store
stays small and mutable while the columnar store stays append-only.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
from datetime import timezone
from typing import Any, Protocol

from dotenv import load_dotenv

from tinvest.common.paths import project_root
from tinvest.runs.models import Run

logger = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_-]+")


def runs_dir() -> Path:
    """Default run directory; override with ``TINVEST_RUNS_DIR``."""
    raw = os.getenv("TINVEST_RUNS_DIR", "").strip()
    if raw:
        return Path(raw)
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
        raw = os.getenv("TINVEST_RUNS_DIR", "").strip()
        if raw:
            return Path(raw)
    return project_root() / "data" / "state" / "runs"


class RunStore(Protocol):
    """Minimal persistence contract shared by the API, TUI and future MCP."""

    def save(self, run: Run) -> None: ...

    def get(self, run_id: str) -> Run | None: ...

    def list(
        self,
        *,
        limit: int | None = 50,
        offset: int = 0,
        experiment: str | None = None,
        status: str | None = None,
    ) -> list[Run]: ...


class FileRunStore:
    """One ``<run>/run.json`` file per run, written atomically."""

    #: Lets the API decide whether a failing ``recover()`` is fatal.
    kind = "file"

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root is not None else runs_dir()
        self._paths: dict[str, Path] = {}

    def save(self, run: Run) -> None:
        directory = self._directory(run)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "run.json"
        _atomic_write_json(path, run.to_dict())
        self._paths[run.id] = path

    def get(self, run_id: str) -> Run | None:
        path = self._paths.get(run_id)
        if path is None:
            self._scan()
            path = self._paths.get(run_id)
        if path is None:
            return None
        return self._read(path)

    def list(
        self,
        *,
        limit: int | None = 50,
        offset: int = 0,
        experiment: str | None = None,
        status: str | None = None,
    ) -> list[Run]:
        # Rescan on every call so a TUI and an API process sharing the same
        # directory see each other's runs.
        self._scan()
        runs = [
            run
            for run in (self._read(path) for path in self._paths.values())
            if run is not None
            and (experiment is None or run.experiment == experiment)
            and (status is None or run.status == status)
        ]
        runs.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        start = max(0, offset)
        if limit is None:
            return runs[start:]
        return runs[start : start + max(0, limit)]

    def _directory(self, run: Run) -> Path:
        stamp = run.created_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        experiment = _SAFE_NAME.sub("_", run.experiment).strip("_") or "run"
        return self.root / f"{stamp}_{experiment}_{run.id[:8]}"

    def _scan(self) -> None:
        paths: dict[str, Path] = {}
        for path in sorted(self.root.glob("*/run.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("Skipping unreadable run file: %s", path)
                continue
            if not isinstance(payload, dict):
                logger.warning("Skipping run file with unexpected payload: %s", path)
                continue
            run_id = payload.get("id")
            if not run_id:
                logger.warning("Skipping run file without id: %s", path)
                continue
            paths[str(run_id)] = path
        self._paths = paths

    def _read(self, path: Path) -> Run | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return Run.from_dict(payload)
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("Skipping invalid run file: %s", path, exc_info=True)
            return None


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write via a temporary sibling and ``os.replace``.

    A crash leaves the previous complete file (or no file), never a half-written
    JSON document that the history view would have to special-case.
    """
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False, default=str)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)

