"""Apply pending SQL migrations under a PostgreSQL advisory lock.

Two API containers may boot at the same time. A transaction-scoped advisory
lock serializes them; the loser waits, then sees the winner's rows in
``schema_migrations`` and skips the work.
"""

from __future__ import annotations

import logging

import psycopg

from tinvest.db.migrations import MIGRATIONS

logger = logging.getLogger(__name__)

#: Any stable 64-bit key works; this spells "tinv".
ADVISORY_LOCK_KEY = 0x74696E76

SCHEMA_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def apply_migrations(connection: psycopg.Connection) -> list[str]:
    """Create the schema and apply every migration not yet recorded.

    Returns the versions applied in this call (empty when the schema is
    already up to date).
    """
    applied: list[str] = []
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (ADVISORY_LOCK_KEY,))
        connection.execute(SCHEMA_MIGRATIONS_TABLE)
        known = {
            row["version"]
            for row in connection.execute("SELECT version FROM schema_migrations").fetchall()
        }
        for version, statements in MIGRATIONS:
            if version in known:
                continue
            for statement in statements:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)",
                (version,),
            )
            applied.append(version)
            logger.info("Applied database migration %s", version)
    return applied
