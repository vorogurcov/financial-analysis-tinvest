# shellcheck shell=bash
#
# Seed import/verification shared by install.sh and `tinvest reseed`.
#
# The seed is a gzip'ed ClickHouse Native dump of the default portfolio plus a
# manifest that pins the schema version, row counts, the sample/catalog ids and
# a sha256 per file. Rules (plans/distribution.md §5):
#
# * the manifest's ch_schema_version must equal the code's latest migration,
#   otherwise the seed is skipped (a reseed with a mismatched seed is fatal);
# * import is idempotent: a non-empty sample_publications means "already done";
# * files are hashed before the first byte is imported, and row counts, the
#   sample id, the date range and the ticker set are verified afterwards.
#
# This file must be sourced after lib/common.sh.

#: Import order is intentional: sample_publications is the idempotency marker,
#: so it is written last. Every ReplacingMergeTree table is read with FINAL and
#: re-importing a file is therefore harmless.
SEED_TABLES=(
    candles_daily
    universe_catalog
    universe_builds
    fetch_errors
    dropped_returns
    panel_daily
    market_daily
    ch_schema_migrations
    sample_publications
)

seed_dir() {
    printf '%s\n' "$PREFIX/share/seed"
}

seed_manifest() {
    printf '%s\n' "$(seed_dir)/manifest.json"
}

#: Latest migration id known to the installed application code.
seed_schema_version() {
    [ -x "$VENV_PY" ] || die "Virtualenv python missing: $VENV_PY"
    (
        cd "$PREFIX/app" || die "Cannot cd to $PREFIX/app"
        "$VENV_PY" -c 'from tinvest.clickhouse.schema import CH_MIGRATIONS
print(CH_MIGRATIONS[-1][0])'
    )
}

#: One top-level manifest value (scalars are printed raw, containers as JSON).
seed_manifest_value() {
    local key=$1 manifest
    manifest=$(seed_manifest)
    [ -f "$manifest" ] || die "Seed manifest missing: $manifest"
    "$RUNTIME_PY" - "$manifest" "$key" <<'PY'
import json
import sys

manifest = json.load(open(sys.argv[1], encoding="utf-8"))
key = sys.argv[2]
if key not in manifest:
    raise SystemExit(f"manifest has no key {key!r}")
value = manifest[key]
print(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
PY
}

#: Expected row count for one table from the seed manifest.
seed_table_rows() {
    local table=$1 manifest
    manifest=$(seed_manifest)
    [ -f "$manifest" ] || die "Seed manifest missing: $manifest"
    "$RUNTIME_PY" - "$manifest" "$table" <<'PY'
import json
import sys

manifest = json.load(open(sys.argv[1], encoding="utf-8"))
rows = manifest.get("rows") or {}
if sys.argv[2] not in rows:
    raise SystemExit(f"manifest has no row count for {sys.argv[2]!r}")
print(int(rows[sys.argv[2]]))
PY
}

#: True when the seed was already imported (sample_publications is the marker).
seed_already_imported() {
    local count
    count=$(ch_query "SELECT count() FROM \`$CH_DB\`.sample_publications" 2>/dev/null || true)
    case $count in
        '' | *[!0-9]*) return 1 ;;
    esac
    [ "$count" -gt 0 ]
}

#: sha256 of every seed file against the manifest, before anything is written.
seed_verify_hashes() {
    local manifest
    manifest=$(seed_manifest)
    "$RUNTIME_PY" - "$manifest" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

manifest_path = Path(sys.argv[1])
manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
directory = manifest_path.parent / "clickhouse"
expected = manifest.get("sha256") or {}
if not expected:
    raise SystemExit("seed manifest has no sha256 map")
errors = []
for name, want in expected.items():
    path = directory / name
    if not path.is_file():
        errors.append(f"missing file: {path}")
        continue
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    got = digest.hexdigest()
    if got != want:
        errors.append(f"sha256 mismatch for {name}: expected {want}, got {got}")
if errors:
    for line in errors:
        print(f"ERROR: {line}", file=sys.stderr)
    raise SystemExit(1)
print(f"seed hashes OK ({len(expected)} files)")
PY
}

#: Row counts, sample id, date range and ticker set against a running server.
seed_verify_content() {
    local manifest
    manifest=$(seed_manifest)
    (
        cd "$PREFIX/app" || die "Cannot cd to $PREFIX/app"
        TINVEST_SEED_MANIFEST="$manifest" "$VENV_PY" - <<'PY'
import json
import os
import sys
from datetime import datetime, timezone

from tinvest.clickhouse.client import get_client

manifest_path = os.environ["TINVEST_SEED_MANIFEST"]
manifest = json.loads(open(manifest_path, encoding="utf-8").read())
client = get_client()
database = os.environ.get("TINVEST_CLICKHOUSE_DB", "tinvest")


def scalar(query):
    rows = client.query(query).result_rows
    return rows[0][0] if rows else None


def utc(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


errors = []
for table, want in (manifest.get("rows") or {}).items():
    # fetch_errors is an append-only MergeTree journal: FINAL is illegal there.
    final = "" if table == "fetch_errors" else " FINAL"
    got = scalar(f"SELECT count() FROM `{database}`.`{table}`{final}")
    if got != want:
        errors.append(f"{table}: expected {want} rows, found {got}")

sample_id = manifest.get("sample_id")
catalog_id = manifest.get("catalog_id")
if sample_id:
    got = scalar(
        f"SELECT count() FROM `{database}`.sample_publications "
        f"WHERE sample_id = '{sample_id}'"
    )
    if not got:
        errors.append(f"sample_publications has no sample_id {sample_id!r}")

if sample_id and manifest.get("panel_start") and manifest.get("panel_end"):
    row = client.query(
        f"SELECT min(time), max(time) FROM `{database}`.panel_daily FINAL "
        f"WHERE sample_id = '{sample_id}'"
    ).result_rows[0]
    if row[0] is None:
        errors.append(f"panel_daily has no rows for sample_id {sample_id!r}")
    else:
        want_start = utc(manifest["panel_start"])
        want_end = utc(manifest["panel_end"])
        if utc(row[0]) != want_start or utc(row[1]) != want_end:
            errors.append(
                "panel_daily range mismatch: "
                f"expected {want_start.isoformat()}..{want_end.isoformat()}, "
                f"found {utc(row[0]).isoformat()}..{utc(row[1]).isoformat()}"
            )

if sample_id and manifest.get("tickers"):
    rows = client.query(
        f"SELECT DISTINCT ticker FROM `{database}`.panel_daily FINAL "
        f"WHERE sample_id = '{sample_id}' ORDER BY ticker"
    ).result_rows
    got = sorted(str(row[0]) for row in rows)
    want = sorted(str(ticker) for ticker in manifest["tickers"])
    if got != want:
        errors.append(f"panel_daily tickers differ: expected {want}, found {got}")

if catalog_id:
    got = scalar(
        f"SELECT count() FROM `{database}`.universe_catalog FINAL "
        f"WHERE catalog_id = '{catalog_id}'"
    )
    if not got:
        errors.append(f"universe_catalog has no catalog_id {catalog_id!r}")

if errors:
    for line in errors:
        print(f"ERROR: {line}", file=sys.stderr)
    raise SystemExit(1)
rows = sum((manifest.get("rows") or {}).values())
print(f"seed content OK: sample_id={sample_id}, catalog_id={catalog_id}, rows={rows}")
PY
    )
}

#: Import the seed. ``RESEED=1`` drops the database first (caller must have
#: validated --force) and is the only way to replace an existing sample.
seed_import() {
    local manifest table file
    manifest=$(seed_manifest)
    [ -f "$manifest" ] || die "Seed manifest missing: $manifest"

    local wanted current
    wanted=$(seed_manifest_value ch_schema_version)
    current=$(seed_schema_version)
    if [ "$wanted" != "$current" ]; then
        if [ "${RESEED:-0}" = "1" ]; then
            die "Seed was built for ClickHouse schema $wanted, but the code expects $current. Rebuild the seed (packaging/portable/make_seed.py)."
        fi
        warn "Seed was built for ClickHouse schema $wanted, code is at $current: seed import skipped (use --reseed only with a matching seed)."
        return 0
    fi

    if [ "${RESEED:-0}" = "1" ]; then
        log "Dropping database $CH_DB for --reseed..."
        ch_run --query "DROP DATABASE IF EXISTS \`$CH_DB\`" || die "Could not drop database $CH_DB"
        ensure_schema_ch
    elif seed_already_imported; then
        log "Seed already imported (sample_publications is not empty); skipping."
        return 0
    fi

    seed_verify_hashes
    local expected_rows
    for table in "${SEED_TABLES[@]}"; do
        file="$PREFIX/share/seed/clickhouse/$table.native.gz"
        [ -f "$file" ] || die "Seed file missing: $file"
        expected_rows=$(seed_table_rows "$table")
        if [ "$expected_rows" = "0" ]; then
            # ClickHouse rejects an empty Native stream with NO_DATA_TO_INSERT;
            # the table already exists (migrations), so there is nothing to do.
            log "Skipping empty table $table"
            continue
        fi
        log "Importing $table ($expected_rows rows)..."
        gzip -dc "$file" | ch_insert_native "$table" || die "Failed to import $table"
    done
    seed_verify_content
}
