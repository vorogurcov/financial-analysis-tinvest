"""Choose a :class:`~tinvest.runs.store.RunStore` implementation.

Rules (``TINVEST_RUN_STORE`` x DSN):

=============  =========  =========================
kind           DSN        result
=============  =========  =========================
``file``       any        ``FileRunStore``
``postgres``   missing    configuration error
``postgres``   present    ``PostgresRunStore``
``auto``       present    ``PostgresRunStore``
``auto``       missing    ``FileRunStore``
=============  =========  =========================

``auto`` is the default. Commands that must stay offline (``--demo``) pass
``kind="file"`` explicitly so a developer's DSN never changes their behavior.
"""

from __future__ import annotations

from pathlib import Path

from tinvest.db.config import database_url, store_kind
from tinvest.runs.store import FileRunStore, RunStore

FILE_KIND = "file"
POSTGRES_KIND = "postgres"
AUTO_KIND = "auto"


def resolve_store_kind(
    kind: str | None = None,
    dsn: str | None = None,
) -> str:
    """Resolve ``auto`` into the concrete store kind that would be built."""
    selected = _requested_kind(kind)
    if selected == AUTO_KIND:
        return POSTGRES_KIND if database_url(dsn) else FILE_KIND
    return selected


def build_run_store(
    *,
    kind: str | None = None,
    dsn: str | None = None,
    runs_dir: Path | str | None = None,
) -> RunStore:
    """Build the configured run store without connecting to PostgreSQL.

    ``PostgresRunStore`` opens its pool lazily on the first operation, so
    building the service during startup never requires a reachable database.
    """
    selected = resolve_store_kind(kind, dsn)
    if selected == FILE_KIND:
        return FileRunStore(runs_dir)

    resolved_dsn = database_url(dsn)
    if not resolved_dsn:
        raise RuntimeError(
            "TINVEST_DATABASE_URL is required when TINVEST_RUN_STORE=postgres"
        )
    try:
        from tinvest.runs.store_postgres import PostgresRunStore
    except ModuleNotFoundError as exc:  # pragma: no cover - dependency is declared
        raise RuntimeError(
            "PostgreSQL support requires the 'psycopg' and 'psycopg-pool' packages. "
            "Install the backend dependencies with 'uv sync'."
        ) from exc
    return PostgresRunStore(dsn=resolved_dsn)


def _requested_kind(kind: str | None) -> str:
    selected = kind.strip().lower() if kind is not None else store_kind()
    if not selected:
        selected = AUTO_KIND
    if selected not in (AUTO_KIND, FILE_KIND, POSTGRES_KIND):
        allowed = ", ".join((AUTO_KIND, FILE_KIND, POSTGRES_KIND))
        raise ValueError(
            f"Unknown run store kind {selected!r}; expected one of: {allowed}"
        )
    return selected


__all__ = [
    "AUTO_KIND",
    "FILE_KIND",
    "POSTGRES_KIND",
    "build_run_store",
    "resolve_store_kind",
]
