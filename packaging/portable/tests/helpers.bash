#!/usr/bin/env bash
#
# Shared fixture for the bats tests. It builds a fake, complete archive tree:
# real scripts and templates from packaging/portable, stub binaries for the
# pieces that only the CI build produces (runtime, ClickHouse, PostgreSQL,
# wheels), and a tiny seed manifest.
#
# The tests never execute the stubs: --dry-run renders the configuration and
# exits, and the launcher tests only use commands that need no services.

REPO_ROOT=$(cd "$BATS_TEST_DIRNAME/../../.." && pwd)
PKG_DIR="$REPO_ROOT/packaging/portable"
ARCHIVE=""
PREFIX=""
DATA=""
ETC=""
BIN=""
WORK=""

#: A per-test scratch root; BATS_TEST_TMPDIR only exists in newer bats.
new_workdir() {
    WORK=$(mktemp -d "${TMPDIR:-/tmp}/tinvest-test.XXXXXX")
}

make_fake_archive() {
    ARCHIVE="$WORK/archive"
    mkdir -p "$ARCHIVE"
    cp -a "$PKG_DIR/." "$ARCHIVE/"
    # The release job chmods these before packing; the git checkout on CI may
    # have lost the executable bit (core.filemode=false on some filesystems).
    chmod +x "$ARCHIVE/install.sh" "$ARCHIVE/uninstall.sh" "$ARCHIVE/bin/tinvest"

    # A tiny seed is enough for the preflight; --dry-run never reads the files.
    rm -rf "$ARCHIVE/share/seed"
    mkdir -p "$ARCHIVE/share/seed"
    cat >"$ARCHIVE/share/seed/manifest.json" <<'JSON'
{
  "doc": "seed",
  "app_version": "0.1.0",
  "ch_schema_version": "0002_market_source",
  "sample_id": "sha256:test",
  "catalog_id": "sha256:test",
  "tickers": [],
  "rows": {},
  "sha256": {},
  "clickhouse_version": "25.8.33.6"
}
JSON

    mkdir -p "$ARCHIVE/app/tinvest" \
        "$ARCHIVE/runtime/bin" \
        "$ARCHIVE/vendor/wheels" \
        "$ARCHIVE/vendor/lib" \
        "$ARCHIVE/vendor/certs" \
        "$ARCHIVE/vendor/postgres/bin" \
        "$ARCHIVE/vendor/postgres/share" \
        "$ARCHIVE/dist-info"
    cp "$REPO_ROOT/src/backend/pyproject.toml" "$ARCHIVE/app/"
    cp "$REPO_ROOT/src/backend/uv.lock" "$ARCHIVE/app/"
    cp "$REPO_ROOT/src/backend/docker/certs/"*.crt "$ARCHIVE/vendor/certs/"

    printf '#!/bin/sh\necho "Python 3.12.0"\n' >"$ARCHIVE/runtime/bin/python3.12"
    printf '#!/bin/sh\nexit 0\n' >"$ARCHIVE/runtime/bin/uv"
    printf '#!/bin/sh\nexit 0\n' >"$ARCHIVE/vendor/clickhouse"
    local binary
    for binary in initdb pg_ctl psql pg_isready createdb; do
        printf '#!/bin/sh\nexit 0\n' >"$ARCHIVE/vendor/postgres/bin/$binary"
    done
    chmod +x "$ARCHIVE/runtime/bin/python3.12" "$ARCHIVE/runtime/bin/uv" \
        "$ARCHIVE/vendor/clickhouse" "$ARCHIVE/vendor/postgres/bin/"*

    cat >"$ARCHIVE/dist-info/manifest.json" <<'JSON'
{"doc": "distribution", "version": "0.1.0", "git_commit": "test"}
JSON
}

remove_fake_archive() {
    if [ -n "$WORK" ] && [ -e "$WORK" ]; then
        rm -rf "$WORK"
    fi
    ARCHIVE=""
    PREFIX=""
    DATA=""
    ETC=""
    BIN=""
}

#: Install the fake archive into a scratch prefix, bypassing install.sh.
#: Every launcher command used by the tests (version/help/token/status) needs
#: no runtime and no services.
make_installed_tree() {
    PREFIX="$WORK/prefix"
    DATA="$WORK/data"
    ETC="$WORK/etc"
    BIN="$WORK/bin"
    mkdir -p "$PREFIX" "$DATA" "$ETC" "$BIN"
    cp -a "$ARCHIVE/." "$PREFIX/"
    mkdir -p "$PREFIX/app/tinvest"
    touch "$PREFIX/.installed"

    cat >"$PREFIX/share/paths.conf" <<EOF
PREFIX=$PREFIX
DATA=$DATA
ETC=$ETC
BIN=$BIN
PG_ENABLED=0
PG_PORT=15432
CH_TCP_PORT=19000
EOF

    cat >"$ETC/config.env" <<'EOF'
TINVEST_TOKEN=
TINVEST_API_HOST=127.0.0.1
TINVEST_API_PORT=18000
TINVEST_RUN_STORE=file
TINVEST_DATABASE_URL=
TINVEST_RUNS_DIR=/tmp/tinvest-runs
TINVEST_CLICKHOUSE_HOST=127.0.0.1
TINVEST_CLICKHOUSE_PORT=18123
TINVEST_CLICKHOUSE_DB=tinvest
TINVEST_CLICKHOUSE_USER=tinvest
TINVEST_CLICKHOUSE_PASSWORD=deadbeef
MPLBACKEND=Agg
EOF
    chmod 600 "$ETC/config.env"
    ln -s "$ETC/config.env" "$PREFIX/app/.env"
    ln -s "$PREFIX/bin/tinvest" "$BIN/tinvest"
}
