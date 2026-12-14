"""Forward-only SQL migrations for the run metadata schema.

Migrations live in Python instead of ``.sql`` files so packaging a wheel does
not depend on shipping data files. Each entry is ``(version, statements)`` and
must never be edited after it has been released: append a new version instead.
"""

from __future__ import annotations

from typing import Final

RUNS_TABLE: Final = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,

    schema_version INTEGER NOT NULL DEFAULT 1,

    experiment TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'live',

    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,

    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    sample JSONB,

    sample_fingerprint TEXT,
    sample_meta JSONB,

    git_branch TEXT,
    git_commit TEXT,
    git_dirty BOOLEAN,

    owner_host TEXT,
    owner_pid INTEGER,

    summary JSONB,
    charts JSONB NOT NULL DEFAULT '[]'::jsonb,

    message TEXT,
    error TEXT,

    artifacts JSONB NOT NULL DEFAULT '[]'::jsonb
)
"""

_INDEXES: Final = (
    "CREATE INDEX IF NOT EXISTS runs_created_at_idx ON runs (created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS runs_experiment_status_idx "
    "ON runs (experiment, status, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS runs_status_idx ON runs (status, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS runs_mode_idx ON runs (mode)",
)

#: ``runs`` is a self-contained document: ``summary``/``charts``/``params``
#: differ per experiment and JSONB is the natural fit. Normalize into separate
#: ``run_metrics`` only when aggregate queries over metrics appear.
MIGRATIONS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("0001_runs", (RUNS_TABLE, *_INDEXES)),
    (
        "0002_run_chat_id",
        (
            "ALTER TABLE runs ADD COLUMN IF NOT EXISTS chat_id TEXT",
            "CREATE INDEX IF NOT EXISTS runs_chat_id_idx "
            "ON runs (chat_id, created_at DESC)",
        ),
    ),
    (
        "0003_run_chart_link_fields",
        (
            "ALTER TABLE runs ADD COLUMN IF NOT EXISTS save_charts BOOLEAN NOT NULL DEFAULT TRUE",
            "ALTER TABLE runs ADD COLUMN IF NOT EXISTS session_name TEXT",
        ),
    ),
)
