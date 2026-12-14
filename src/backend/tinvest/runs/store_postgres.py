"""PostgreSQL implementation of :class:`tinvest.runs.store.RunStore`.

Design notes:

* One ``runs`` table with JSONB columns. A run is already a self-contained
  document (``summary``/``charts``/``params`` differ per experiment), so a
  normalized schema would buy nothing until aggregate metric queries exist.
* The constructor never connects. The pool and the schema are opened on the
  first operation, which keeps ``--demo`` and the API health endpoint free of
  a hard database dependency.
* Every statement is parameterized; JSONB values go through
  :func:`tinvest.runs.models.json_safe` so NaN/Infinity never reach ``jsonb``.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import logging
import threading
from typing import Any, Iterator

import psycopg
from psycopg.types.json import Jsonb

from tinvest.db.config import database_url, normalize_dsn, redact_dsn
from tinvest.db.migrate import apply_migrations
from tinvest.db.pool import DEFAULT_MAX_SIZE, DEFAULT_MIN_SIZE, DEFAULT_TIMEOUT, LazyPool
from tinvest.runs.models import LIVE_MODE, SCHEMA_VERSION, Run, json_safe, utc_now

logger = logging.getLogger(__name__)

_COLUMNS: tuple[str, ...] = (
    "id",
    "schema_version",
    "experiment",
    "status",
    "mode",
    "chat_id",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "params",
    "sample",
    "sample_fingerprint",
    "sample_meta",
    "git_branch",
    "git_commit",
    "git_dirty",
    "owner_host",
    "owner_pid",
    "summary",
    "charts",
    "message",
    "error",
    "artifacts",
    "save_charts",
    "session_name",
)

_SELECT_COLUMNS = ", ".join(_COLUMNS)
_INSERT_COLUMNS = ", ".join(_COLUMNS)
_INSERT_VALUES = ", ".join(f"%({name})s" for name in _COLUMNS)
_UPDATE_SET = ", ".join(f"{name} = EXCLUDED.{name}" for name in _COLUMNS if name != "id")

UPSERT_SQL = f"""
INSERT INTO runs ({_INSERT_COLUMNS})
VALUES ({_INSERT_VALUES})
ON CONFLICT (id) DO UPDATE SET
    {_UPDATE_SET}
"""

GET_SQL = f"SELECT {_SELECT_COLUMNS} FROM runs WHERE id = %(id)s"

LIST_SQL = f"""
SELECT {_SELECT_COLUMNS}
FROM runs
WHERE (%(experiment)s::text IS NULL OR experiment = %(experiment)s)
  AND (%(status)s::text IS NULL OR status = %(status)s)
ORDER BY created_at DESC, id DESC
LIMIT %(limit)s OFFSET %(offset)s
"""


class RunStoreError(RuntimeError):
    """A PostgreSQL run-store operation failed.

    Carries a password-free message so callers can log it as-is.
    """


class PostgresRunStore:
    """Share run history through PostgreSQL.

    Satisfies the :class:`tinvest.runs.store.RunStore` protocol: ``save``,
    ``get`` and ``list`` with the same ordering and filters as the file store.
    """

    #: Lets the API decide whether a failing ``recover()`` is fatal.
    kind = "postgres"

    def __init__(
        self,
        dsn: str | None = None,
        *,
        auto_migrate: bool = True,
        min_size: int = DEFAULT_MIN_SIZE,
        max_size: int = DEFAULT_MAX_SIZE,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        resolved = database_url(dsn)
        if not resolved:
            raise RunStoreError(
                "PostgreSQL run store needs a DSN: pass dsn= or set "
                "TINVEST_DATABASE_URL (or TINVEST_DB_DSN)"
            )
        self._dsn = normalize_dsn(resolved)
        self._display_dsn = redact_dsn(self._dsn)
        self._pool = LazyPool(
            self._dsn,
            min_size=min_size,
            max_size=max_size,
            timeout=timeout,
        )
        self._auto_migrate = auto_migrate
        self._migrated = False
        self._migrate_lock = threading.Lock()

    # -- RunStore protocol -------------------------------------------------

    def save(self, run: Run) -> None:
        row = _run_to_row(run)
        with self._connection("save run") as connection:
            connection.execute(UPSERT_SQL, row)

    def get(self, run_id: str) -> Run | None:
        with self._connection("read run") as connection:
            row = connection.execute(GET_SQL, {"id": run_id}).fetchone()
        if row is None:
            return None
        return _row_to_run(row)

    def list(
        self,
        *,
        limit: int | None = 50,
        offset: int = 0,
        experiment: str | None = None,
        status: str | None = None,
    ) -> list[Run]:
        parameters = {
            "experiment": experiment,
            "status": status,
            # ``LIMIT NULL`` means "no limit" in PostgreSQL.
            "limit": None if limit is None else max(0, limit),
            "offset": max(0, offset),
        }
        with self._connection("list runs") as connection:
            rows = connection.execute(LIST_SQL, parameters).fetchall()
        return [_row_to_run(row) for row in rows]

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        """Close pooled connections; the next operation reconnects."""
        self._pool.close()

    def __enter__(self) -> "PostgresRunStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"PostgresRunStore({self._display_dsn!r})"

    # -- internals ---------------------------------------------------------

    @property
    def display_dsn(self) -> str:
        """DSN with the password replaced by ``***``."""
        return self._display_dsn

    @contextmanager
    def _connection(self, operation: str) -> Iterator[psycopg.Connection]:
        self._ensure_schema()
        try:
            with self._pool.connection() as connection:
                yield connection
        except psycopg.Error as exc:
            raise RunStoreError(
                f"PostgreSQL {operation} failed at {self._display_dsn}: {exc}"
            ) from exc

    def _ensure_schema(self) -> None:
        """Apply migrations once per store instance, on first use."""
        if not self._auto_migrate or self._migrated:
            return
        with self._migrate_lock:
            if self._migrated:
                return
            try:
                with self._pool.connection() as connection:
                    apply_migrations(connection)
            except psycopg.Error as exc:
                raise RunStoreError(
                    f"Could not apply database migrations at {self._display_dsn}: {exc}"
                ) from exc
            self._migrated = True


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _json(value: Any) -> Jsonb | None:
    if value is None:
        return None
    return Jsonb(json_safe(value))


def _run_to_row(run: Run) -> dict[str, Any]:
    return {
        "id": run.id,
        "schema_version": SCHEMA_VERSION,
        "experiment": run.experiment,
        "status": run.status,
        "mode": run.mode,
        "chat_id": run.chat_id,
        "created_at": _as_utc(run.created_at) or utc_now(),
        "updated_at": _as_utc(run.updated_at) or utc_now(),
        "started_at": _as_utc(run.started_at),
        "finished_at": _as_utc(run.finished_at),
        "params": _json(run.params or {}),
        "sample": _json(run.sample),
        "sample_fingerprint": run.sample_fingerprint,
        "sample_meta": _json(run.sample_meta),
        "git_branch": run.git_branch,
        "git_commit": run.git_commit,
        "git_dirty": run.git_dirty,
        "owner_host": run.owner_host,
        "owner_pid": run.owner_pid,
        "summary": _json(run.summary),
        "charts": _json(list(run.charts or [])),
        "message": run.message,
        "error": run.error,
        "artifacts": _json(list(run.artifacts or [])),
        "save_charts": bool(run.save_charts),
        "session_name": run.session_name,
    }


def _row_to_run(row: dict[str, Any]) -> Run:
    return Run(
        id=str(row["id"]),
        experiment=str(row["experiment"]),
        status=str(row["status"]),
        created_at=_as_utc(row["created_at"]) or utc_now(),
        updated_at=_as_utc(row["updated_at"]) or utc_now(),
        params=dict(row["params"] or {}),
        sample=dict(row["sample"]) if isinstance(row["sample"], dict) else None,
        mode=str(row.get("mode") or LIVE_MODE),
        chat_id=row.get("chat_id"),
        started_at=_as_utc(row.get("started_at")),
        finished_at=_as_utc(row.get("finished_at")),
        sample_fingerprint=row.get("sample_fingerprint"),
        sample_meta=(
            dict(row["sample_meta"]) if isinstance(row.get("sample_meta"), dict) else None
        ),
        git_branch=row.get("git_branch"),
        git_commit=row.get("git_commit"),
        git_dirty=row.get("git_dirty"),
        owner_host=row.get("owner_host"),
        owner_pid=int(row["owner_pid"]) if row.get("owner_pid") is not None else None,
        summary=row.get("summary"),
        charts=list(row.get("charts") or []),
        message=row.get("message"),
        error=row.get("error"),
        artifacts=list(row.get("artifacts") or []),
        save_charts=(
            True if row.get("save_charts") is None else bool(row.get("save_charts"))
        ),
        session_name=row.get("session_name"),
    )
