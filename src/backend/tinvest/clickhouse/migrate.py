"""Idempotent ClickHouse migrations.

ClickHouse has no advisory locks, so two processes can enter
:func:`ensure_schema` at the same time. Every DDL statement is
``IF NOT EXISTS`` and the applied version lives in a ``ReplacingMergeTree``,
so a concurrent duplicate insert collapses on merge; reads use
``SELECT DISTINCT`` and are correct even before the merge. This is weaker than
the PostgreSQL advisory lock, but a duplicate migration is a no-op here, not a
corruption.

Two rules keep this safe while the schema evolves:

* ``MIGRATIONS_TABLE`` is created before versions are read and is not part of
  ``CH_MIGRATIONS``;
* every statement is one ``client.command`` call, because ClickHouse does not
  accept multi-statement queries.

``ensure_schema`` is not memoized: publication is not a hot path, and one extra
``SELECT DISTINCT`` is cheaper than missing a migration after a restart.
"""

from __future__ import annotations

import logging
from typing import Any

from tinvest.clickhouse.schema import CH_MIGRATIONS, MIGRATIONS_TABLE

logger = logging.getLogger(__name__)


def applied_versions(client: Any) -> set[str]:
    """Versions already recorded in ``ch_schema_migrations``."""
    rows = client.query("SELECT DISTINCT version FROM ch_schema_migrations").result_rows
    return {str(row[0]) for row in rows}


def ensure_schema(client: Any) -> list[str]:
    """Create the migrations table and apply every pending version.

    Returns the versions applied by this call (empty when the schema is
    current). Concurrent duplicate inserts collapse on merge, so no lock is
    needed; see the module docstring for the exact guarantee.
    """
    client.command(MIGRATIONS_TABLE)
    known = applied_versions(client)
    applied: list[str] = []
    for version, statements in CH_MIGRATIONS:
        if version in known:
            continue
        for statement in statements:
            client.command(statement)
        client.insert("ch_schema_migrations", [[version]], column_names=["version"])
        logger.info("Applied ClickHouse migration %s", version)
        applied.append(version)
    return applied
