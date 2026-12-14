"""Import file-backed ``run.json`` history into PostgreSQL.

Deliberately a manual command, never a startup side effect: the import is
visible and cannot surprise a user who starts the API pointed at an empty
database.

Usage::

    cd src/backend
    python -m tinvest.runs.pg_import \\
        --runs-dir data/state/runs \\
        --database-url postgresql://tinvest:tinvest@localhost:5432/tinvest

Existing rows are skipped unless ``--overwrite`` is passed. Corrupt files are
skipped by ``FileRunStore`` with a warning, exactly like the history view.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Protocol

from tinvest.runs.models import Run
from tinvest.runs.store import FileRunStore, runs_dir


class RunSink(Protocol):
    """The subset of a store the importer needs."""

    def save(self, run: Run) -> None: ...

    def get(self, run_id: str) -> Run | None: ...


def import_runs(
    source: FileRunStore,
    target: RunSink | None,
    *,
    dry_run: bool = False,
    overwrite: bool = False,
) -> tuple[int, int]:
    """Copy every readable run; return ``(imported, skipped)`` counts."""
    if not dry_run and target is None:
        raise ValueError("A target store is required unless dry_run=True")

    imported = 0
    skipped = 0
    for run in source.list(limit=None):
        if dry_run:
            print(f"would  {run.id}  {run.experiment}  {run.status}")
            imported += 1
            continue
        assert target is not None
        if not overwrite and target.get(run.id) is not None:
            skipped += 1
            print(f"skip   {run.id}  {run.experiment}  {run.status}")
            continue
        target.save(run)
        print(f"import {run.id}  {run.experiment}  {run.status}")
        imported += 1
    return imported, skipped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tinvest.runs.pg_import",
        description="Import file-backed run history into PostgreSQL.",
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=None,
        help="file run directory (default: data/state/runs or TINVEST_RUNS_DIR)",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL DSN (default: TINVEST_DATABASE_URL or TINVEST_DB_DSN)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list what would be imported without touching the database",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace rows that already exist instead of skipping them",
    )
    args = parser.parse_args(argv)

    directory = Path(args.runs_dir) if args.runs_dir is not None else runs_dir()
    source = FileRunStore(directory)

    if args.dry_run:
        imported, skipped = import_runs(source, None, dry_run=True)
        print(f"Would import {imported} run(s), skipped {skipped}")
        return 0

    # Imported lazily: --dry-run must work on a machine without psycopg or a
    # reachable database, which is exactly the machine that is about to migrate.
    from tinvest.runs.store_postgres import PostgresRunStore

    try:
        with PostgresRunStore(dsn=args.database_url) as target:
            imported, skipped = import_runs(
                source,
                target,
                overwrite=args.overwrite,
            )
    except RuntimeError as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(f"Imported {imported} run(s), skipped {skipped}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
