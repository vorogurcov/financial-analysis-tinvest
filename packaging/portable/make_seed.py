#!/usr/bin/env python3
"""Build the committed default-portfolio seed for the portable distribution.

The seed is a gzip'ed ClickHouse ``FORMAT Native`` dump of one published
sample (``sample_publications``) plus the matching universe catalog and the
journals around them. ``Native`` keeps ``DateTime64(3, 'UTC')``,
``LowCardinality``, ``Nullable``, ``Array`` and ``Bool`` exactly as stored, so
the import needs no type guessing or CSV quoting.

Usage::

    # against the local docker-compose ClickHouse (.env is not read on purpose)
    set -a; . src/backend/.env; set +a
    src/backend/.venv/bin/python packaging/portable/make_seed.py \
        --out packaging/portable/seed

    # refresh the committed seed in CI (see .github/workflows/release-linux.yml)
    python packaging/portable/make_seed.py --out packaging/portable/seed

The HTTP interface is used directly with :mod:`urllib`; the script needs no
``clickhouse_connect`` and no ``clickhouse`` binary. Output is deterministic:
gzip mtime is 0, JSON keys are sorted, so an unchanged database produces
byte-identical files.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

#: Tables in the seed and the predicate that scopes each one. ``FINAL`` is
#: applied to every read: ReplacingMergeTree collapses duplicates only on
#: merge, and the dump must contain the logical, deduplicated state.

TABLES: tuple[tuple[str, str], ...] = (
    ("candles_daily", "FINAL WHERE ticker IN ({tickers})"),
    ("universe_catalog", "FINAL WHERE catalog_id = {catalog}"),
    ("universe_builds", "FINAL WHERE catalog_id = {catalog}"),
    # fetch_errors is an append-only MergeTree journal: FINAL is illegal there.
    ("fetch_errors", "WHERE catalog_id = {catalog}"),
    ("dropped_returns", "FINAL WHERE sample_id = {sample}"),
    ("panel_daily", "FINAL WHERE sample_id = {sample}"),
    ("market_daily", "FINAL WHERE sample_id = {sample}"),
    ("ch_schema_migrations", "FINAL"),
    ("sample_publications", "FINAL WHERE sample_id = {sample}"),
)


class HttpClickHouse:
    """Minimal read-only client over the ClickHouse HTTP interface."""

    def __init__(self, host: str, port: int, user: str, password: str, database: str, secure: bool):
        scheme = "https" if secure else "http"
        self.base = f"{scheme}://{host}:{port}/"
        self.database = database
        self.headers = {"X-ClickHouse-User": user, "X-ClickHouse-Key": password}

    def _post(self, sql: str, *, query_params: dict[str, str] | None = None) -> bytes:
        params = {"database": self.database}
        if query_params:
            params.update(query_params)
        url = self.base + "?" + urlencode(params)
        request = Request(url, data=sql.encode("utf-8"), headers=self.headers, method="POST")
        try:
            with urlopen(request, timeout=300) as response:  # noqa: S310 - fixed http(s) URL
                return response.read()
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace").strip()
            raise SystemExit(f"ClickHouse query failed: {detail}\nSQL: {sql}") from exc

    def text(self, sql: str) -> str:
        return self._post(sql).decode("utf-8").strip()

    def scalar(self, sql: str) -> str:
        return self.text(sql)

    def native(self, sql: str) -> bytes:
        return self._post(sql)


def sql_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def app_version(pyproject: Path) -> str:
    import tomllib

    with pyproject.open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def git_commit(repo: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return result.stdout.strip()


def latest_value(ch: HttpClickHouse, sql: str, what: str) -> str:
    value = ch.scalar(sql)
    if not value:
        raise SystemExit(f"No {what} found in ClickHouse; publish a sample first")
    return value


def build(  # noqa: PLR0913 - a CLI-shaped builder
    ch: HttpClickHouse,
    out: Path,
    *,
    sample_id: str | None,
    catalog_id: str | None,
    pyproject: Path,
    repo: Path,
) -> dict[str, object]:
    sample_id = sample_id or latest_value(
        ch,
        "SELECT sample_id FROM sample_publications ORDER BY published_at DESC LIMIT 1",
        "sample_publications row",
    )
    catalog_id = catalog_id or latest_value(
        ch,
        "SELECT catalog_id FROM universe_builds ORDER BY built_at DESC LIMIT 1",
        "universe_builds row",
    )

    tickers = [
        row
        for row in ch.text(
            "SELECT DISTINCT ticker FROM panel_daily FINAL "
            f"WHERE sample_id = {sql_quote(sample_id)} ORDER BY ticker"
        ).splitlines()
        if row
    ]
    if not tickers:
        raise SystemExit(f"panel_daily has no rows for sample_id={sample_id!r}")
    ticker_sql = ", ".join(sql_quote(ticker) for ticker in tickers)

    panel_start, panel_end = ch.text(
        "SELECT formatDateTime(min(time), '%Y-%m-%dT%H:%i:%SZ', 'UTC'), "
        "formatDateTime(max(time), '%Y-%m-%dT%H:%i:%SZ', 'UTC') "
        f"FROM panel_daily FINAL WHERE sample_id = {sql_quote(sample_id)}"
    ).split("\t")

    values = {
        "sample": sql_quote(sample_id),
        "catalog": sql_quote(catalog_id),
        "tickers": ticker_sql,
    }

    clickhouse_dir = out / "clickhouse"
    clickhouse_dir.mkdir(parents=True, exist_ok=True)
    rows: dict[str, int] = {}
    hashes: dict[str, str] = {}

    for table, suffix in TABLES:
        predicate = suffix.format(**values)
        count = int(
            ch.scalar(
                f"SELECT count() FROM {ch.database}.{table} {predicate}"
            )
        )
        data = ch.native(f"SELECT * FROM {ch.database}.{table} {predicate} FORMAT Native")
        name = f"{table}.native.gz"
        path = clickhouse_dir / name
        buffer = io.BytesIO()
        with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as gz:
            gz.write(data)
        path.write_bytes(buffer.getvalue())
        rows[table] = count
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"  {name}: {count} rows, {path.stat().st_size} bytes", flush=True)

    manifest: dict[str, object] = {
        "doc": "seed",
        "app_version": app_version(pyproject),
        "ch_schema_version": latest_value(
            ch, "SELECT max(version) FROM ch_schema_migrations", "migration row"
        ),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%i:%SZ"),
        "git_commit": git_commit(repo),
        "sample_id": sample_id,
        "catalog_id": catalog_id,
        "tickers": tickers,
        "panel_start": panel_start,
        "panel_end": panel_end,
        "rows": rows,
        "sha256": hashes,
        "clickhouse_version": ch.scalar("SELECT version()"),
    }
    manifest_path = out / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    total = sum(rows.values())
    print(f"seed written to {out} ({len(tickers)} tickers, {total} rows)", flush=True)
    return manifest


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "share" / "seed")
    parser.add_argument("--sample-id", default=None)
    parser.add_argument("--catalog-id", default=None)
    parser.add_argument("--app-pyproject", type=Path, default=repo_root() / "src/backend/pyproject.toml")
    parser.add_argument("--host", default=os.environ.get("TINVEST_CLICKHOUSE_HOST", ""))
    parser.add_argument("--port", type=int, default=int(os.environ.get("TINVEST_CLICKHOUSE_PORT", "8123")))
    parser.add_argument("--user", default=os.environ.get("TINVEST_CLICKHOUSE_USER", "default"))
    parser.add_argument("--password", default=os.environ.get("TINVEST_CLICKHOUSE_PASSWORD", ""))
    parser.add_argument("--database", default=os.environ.get("TINVEST_CLICKHOUSE_DB", "tinvest"))
    parser.add_argument(
        "--secure",
        action="store_true",
        default=os.environ.get("TINVEST_CLICKHOUSE_SECURE", "").lower() in {"1", "true", "yes", "on"},
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not args.host:
        raise SystemExit(
            "TINVEST_CLICKHOUSE_HOST (or --host) is required; the seed is built from a running ClickHouse"
        )
    if not args.app_pyproject.is_file():
        raise SystemExit(f"pyproject not found: {args.app_pyproject}")
    ch = HttpClickHouse(
        args.host, args.port, args.user, args.password, args.database, args.secure
    )
    print(f"Reading {args.database} from {ch.base}", flush=True)
    build(
        ch,
        args.out.resolve(),
        sample_id=args.sample_id,
        catalog_id=args.catalog_id,
        pyproject=args.app_pyproject,
        repo=repo_root(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
