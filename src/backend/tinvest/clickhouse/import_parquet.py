"""Import the parquet-backed research panel into ClickHouse.

A manual command, never a startup side effect (the same rule as
``tinvest.runs.pg_import``): the import is visible and cannot surprise a user
who starts the API pointed at an empty database.

Usage::

    cd src/backend
    uv run python -m tinvest.clickhouse.import_parquet --dry-run
    uv run python -m tinvest.clickhouse.import_parquet --verify

``load_panel`` has one expected side effect: it rewrites
``data/processed/dropped_returns.csv``. The identity of the sample is the same
one publication uses, so a repeated import of unchanged parquet data hits the
registry early-exit and writes nothing; ``--force`` is needed only for a manual
rewrite.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from tinvest.clickhouse.client import is_enabled, reset_client
from tinvest.clickhouse.config import (
    DATABASE_ENV,
    HOST_ENV,
    PASSWORD_ENV,
    PORT_ENV,
    USER_ENV,
)
from tinvest.clickhouse.errors import ClickHouseError
from tinvest.clickhouse.identity import sample_content_id
from tinvest.clickhouse.publish import publish_sample
from tinvest.clickhouse.reader import count_rows
from tinvest.common.cancel import RunCancelled
from tinvest.common.paths import project_root
from tinvest.execution.period import resolve_period
from tinvest.execution.sample import SampleBundle, SampleKey
from tinvest.portfolios.models import DEFAULT_PORTFOLIO_TICKERS
from tinvest.research.panel import equal_weight_market, load_panel
from tinvest.research.universe import moscow_today, read_universe

#: CLI flag -> environment variable. Passing a flag is a process-wide override.
_OVERRIDES = (
    ("host", HOST_ENV),
    ("port", PORT_ENV),
    ("user", USER_ENV),
    ("password", PASSWORD_ENV),
    ("database", DATABASE_ENV),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tinvest.clickhouse.import_parquet",
        description="Publish the parquet research panel to ClickHouse.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="data root (default: project root)",
    )
    parser.add_argument(
        "--return-jump",
        type=float,
        default=0.5,
        help="jump filter the panel was built with (default: 0.5)",
    )
    parser.add_argument("--host", default=None, help=f"override {HOST_ENV}")
    parser.add_argument("--port", type=int, default=None, help=f"override {PORT_ENV}")
    parser.add_argument("--user", default=None, help=f"override {USER_ENV}")
    parser.add_argument("--password", default=None, help=f"override {PASSWORD_ENV}")
    parser.add_argument("--database", default=None, help=f"override {DATABASE_ENV}")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print sample_id and sizes without touching ClickHouse",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="compare count_rows with len(panel)/len(market) after writing",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="rewrite an already published sample_id",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _apply_overrides(args)
    root = Path(args.data_dir) if args.data_dir is not None else project_root()

    try:
        panel = load_panel(root, return_jump=args.return_jump)
        universe = read_universe(root)
    except FileNotFoundError as exc:
        print(f"Data is not available: {exc}", file=sys.stderr)
        return 1
    market = equal_weight_market(panel)
    today = moscow_today()
    period_start, period_end = resolve_period({}, today=today)
    bundle = SampleBundle(
        key=SampleKey(
            as_of=today,
            min_bars=0,
            return_jump=args.return_jump,
            refresh=False,
            tickers=DEFAULT_PORTFOLIO_TICKERS,
            start=period_start,
            end=period_end,
        ),
        universe=universe,
        panel=panel,
        market=market,
    )
    sample_id = sample_content_id(bundle)
    print(f"sample_id   {sample_id}")
    print(f"panel rows  {len(panel)}")
    print(f"market rows {len(market)}")

    if args.dry_run:
        print("dry run: nothing was written")
        return 0
    if not is_enabled():
        print(
            "ClickHouse is disabled: set TINVEST_CLICKHOUSE_HOST or pass --host.",
            file=sys.stderr,
        )
        return 1

    try:
        artifacts = publish_sample(bundle, return_jump=args.return_jump, force=args.force)
    except (ClickHouseError, RunCancelled) as exc:
        print(f"Publication failed: {exc}", file=sys.stderr)
        return 1

    if not artifacts:
        print("Sample is already published; pass --force to write it again.")
    for artifact in artifacts:
        print(
            f"wrote {artifact.get('table')}  rows={artifact.get('rows')}  "
            f"status={artifact.get('status')}"
        )

    if args.verify:
        counts = count_rows(sample_id=sample_id)
        print(f"verified panel={counts['panel']} market={counts['market']}")
        if counts["panel"] != len(panel) or counts["market"] != len(market):
            print(
                "Verification failed: ClickHouse row counts do not match the panel.",
                file=sys.stderr,
            )
            return 1
    return 0


def _apply_overrides(args: argparse.Namespace) -> None:
    changed = False
    for attribute, variable in _OVERRIDES:
        value = getattr(args, attribute)
        if value is not None:
            os.environ[variable] = str(value)
            changed = True
    if changed:
        # The cached client was built for the old env; the override wins.
        reset_client()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
