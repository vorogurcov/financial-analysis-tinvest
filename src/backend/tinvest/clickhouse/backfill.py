"""One-off transfer of the file-stored candles into ``candles_daily``.

This is the §9.1 procedure of the ClickHouse-as-source-of-truth plan: a single
manual command, never a startup side effect and never a second permanent path.
It exists so the history already downloaded into ``data/processed/*`` does not
have to be fetched again, and it deliberately obeys the rules that keep
ClickHouse the only truth:

* only candles are transferred: the catalog is rebuilt from the API by the
  first live run, and the panel/market are always derived from ``candles_daily``;
* ``fetched_at`` is the parquet file's mtime, clamped to ``now - 1s`` and never
  ``now()``: a row downloaded from the API later must always win over an
  imported one;
* duplicates inside a file are collapsed with ``drop_duplicates("time",
  keep="last")`` before the insert — ``ReplacingMergeTree`` deduplicates by
  version, not by key;
* ``class_code``/``figi`` come from ``universe.parquet`` when it exists;
  a ticker missing there falls back to ``TQBR``/``""`` with a warning;
* ``source='backfill'`` keeps the provenance visible in SQL.

Usage::

    cd src/backend
    uv run python -m tinvest.clickhouse.backfill --dry-run
    uv run python -m tinvest.clickhouse.backfill

Inside the compose stack::

    docker compose exec backend python -m tinvest.clickhouse.backfill
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
from typing import Any, Final

import pandas as pd

from tinvest.clickhouse.candles import (
    DEFAULT_CLASS_CODE,
    count_candles,
    write_candles_daily,
)
from tinvest.clickhouse.client import get_client, is_enabled, reset_client
from tinvest.clickhouse.config import (
    DATABASE_ENV,
    HOST_ENV,
    PASSWORD_ENV,
    PORT_ENV,
    USER_ENV,
)
from tinvest.clickhouse.errors import ClickHouseError
from tinvest.clickhouse.migrate import ensure_schema
from tinvest.client.frames import CandleFrame

#: Provenance of every row written by this command.
SOURCE: Final = "backfill"

#: Column order of a candle frame, identical to ``storage.io.read_candles``.
_CANDLE_COLUMNS: Final = ("time", "open", "high", "low", "close", "volume")
_PRICE_COLUMNS: Final = ("open", "high", "low", "close")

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
        prog="python -m tinvest.clickhouse.backfill",
        description="One-off copy of data/processed/*/candles.parquet into ClickHouse.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="data root (default: project root)",
    )
    parser.add_argument("--host", default=None, help=f"override {HOST_ENV}")
    parser.add_argument("--port", type=int, default=None, help=f"override {PORT_ENV}")
    parser.add_argument("--user", default=None, help=f"override {USER_ENV}")
    parser.add_argument("--password", default=None, help=f"override {PASSWORD_ENV}")
    parser.add_argument("--database", default=None, help=f"override {DATABASE_ENV}")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be written without touching ClickHouse",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _apply_overrides(args)

    root = _resolve_root(args.data_dir)
    processed = root / "data" / "processed"
    paths = sorted(processed.glob("*/candles.parquet"))
    if not paths:
        print(f"No candle parquet files under {processed}", file=sys.stderr)
        return 1

    catalog = _load_catalog(processed / "universe.parquet")
    now = datetime.now(timezone.utc)
    rows_total = 0
    duplicate_total = 0
    failures = 0
    missing_catalog: list[str] = []

    client: Any | None = None
    if not args.dry_run:
        if not is_enabled():
            print(
                "ClickHouse is disabled: set TINVEST_CLICKHOUSE_HOST or pass --host.",
                file=sys.stderr,
            )
            return 1
        client = get_client()
        ensure_schema(client)

    for path in paths:
        ticker = path.parent.name.strip().upper()
        class_code, figi = catalog.get(ticker, ("", ""))
        if not class_code:
            class_code, figi = DEFAULT_CLASS_CODE, ""
            missing_catalog.append(ticker)

        try:
            frame, duplicates = _read_frame(path)
        except (OSError, ValueError, KeyError) as exc:
            print(f"{ticker}: cannot read {path}: {exc}", file=sys.stderr)
            failures += 1
            continue

        if duplicates:
            duplicate_total += duplicates
        rows_total += len(frame)
        fetched_at = _fetched_at(path, now=now)
        print(
            f"{ticker:<10} rows={len(frame):<6} dup={duplicates:<4} "
            f"class={class_code} figi={figi or '-'} "
            f"fetched_at={fetched_at:%Y-%m-%d %H:%M:%S}Z"
        )
        if args.dry_run or frame.empty:
            continue

        try:
            write_candles_daily(
                client,
                ticker,
                CandleFrame.build(frame),
                class_code=class_code,
                figi=figi,
                source=SOURCE,
                fetched_at=fetched_at,
            )
        except ClickHouseError as exc:
            print(f"{ticker}: write failed: {exc}", file=sys.stderr)
            failures += 1

    if missing_catalog:
        print(
            "warning: not in universe.parquet, imported as "
            f"{DEFAULT_CLASS_CODE}/'': {', '.join(missing_catalog)}",
            file=sys.stderr,
        )
    print(
        f"tickers={len(paths)} rows={rows_total} duplicates={duplicate_total} "
        f"failures={failures}"
    )

    if args.dry_run:
        print("dry run: nothing was written")
        return 0 if failures == 0 else 1
    print(f"candles_daily now holds {count_candles(client)} rows in ClickHouse")
    return 0 if failures == 0 else 1


def _resolve_root(data_dir: Path | None) -> Path:
    """Explicit ``--data-dir`` wins; otherwise locate the project root."""
    if data_dir is not None:
        return Path(data_dir)
    # Imported here so ``--dry-run`` and tests do not need the path helper.
    from tinvest.common.paths import project_root

    return Path(project_root())


def _read_frame(path: Path) -> tuple[pd.DataFrame, int]:
    """Read one ``candles.parquet`` and collapse duplicate timestamps.

    Returns the frame in the exact column order ``write_candles_daily`` expects
    plus the number of collapsed duplicates. Reading the parquet directly keeps
    this one-off command free of any legacy import.
    """
    raw = pd.read_parquet(path)
    missing = [column for column in _CANDLE_COLUMNS if column not in raw.columns]
    if missing:
        raise ValueError(f"missing columns: {', '.join(missing)}")

    frame = raw.loc[:, list(_CANDLE_COLUMNS)].copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True, errors="raise")
    for column in _PRICE_COLUMNS:
        frame[column] = pd.to_numeric(frame[column], errors="raise").astype("float64")
    frame["volume"] = pd.to_numeric(frame["volume"], errors="raise").astype("int64")
    frame = frame.sort_values("time", kind="stable").reset_index(drop=True)

    before = len(frame)
    frame = frame.drop_duplicates(subset="time", keep="last").reset_index(drop=True)
    return frame, before - len(frame)


def _load_catalog(path: Path) -> dict[str, tuple[str, str]]:
    """``ticker -> (class_code, figi)`` from the file catalog, if present."""
    if not path.is_file():
        print(
            f"warning: {path} not found; every ticker imports as "
            f"{DEFAULT_CLASS_CODE}/''",
            file=sys.stderr,
        )
        return {}
    frame = pd.read_parquet(path, columns=["ticker", "class_code", "figi"])
    mapping: dict[str, tuple[str, str]] = {}
    for row in frame.itertuples(index=False):
        ticker = str(row.ticker).strip().upper()
        class_code = str(row.class_code).strip()
        mapping[ticker] = (class_code or DEFAULT_CLASS_CODE, str(row.figi).strip())
    return mapping


def _fetched_at(path: Path, *, now: datetime) -> datetime:
    """Backdate imported rows to the file mtime, never to ``now()``.

    Newer API rows must always win in ``ReplacingMergeTree(fetched_at)``. A
    mtime ahead of the clock (a copied file, a skewed share) is clamped to
    ``now - 1s`` so it still cannot outrank a later live fetch.
    """
    mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return min(mtime, now - timedelta(seconds=1))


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
