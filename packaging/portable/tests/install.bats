#!/usr/bin/env bats
#
# install.sh contract: --dry-run renders every config and touches nothing else.

load helpers

setup() {
    new_workdir
    make_fake_archive
    PREFIX=$WORK/prefix
    DATA=$WORK/data
    ETC=$WORK/etc
    BIN=$WORK/bin
}

teardown() {
    remove_fake_archive
}

dry_run() {
    run "$ARCHIVE/install.sh" --dry-run \
        --prefix "$PREFIX" --data-dir "$DATA" --etc-dir "$ETC" --bin-dir "$BIN" "$@"
}

@test "dry-run renders the config and leaves the target dirs alone" {
    dry_run
    [ "$status" -eq 0 ]
    [ ! -e "$PREFIX" ]
    [ ! -e "$DATA" ]
    [ ! -e "$ETC" ]

    stage=$(printf '%s\n' "$output" | sed -n 's/^Dry run: rendering the configuration into //p')
    [ -n "$stage" ]
    [ -f "$stage/etc/config.env" ]
    [ -f "$stage/etc/clickhouse/config.xml" ]
    [ -f "$stage/etc/clickhouse/users.xml" ]
    [ -f "$stage/etc/postgres/postgresql.conf" ]
    [ -f "$stage/etc/postgres/pg_hba.conf" ]
    [ -f "$stage/prefix/share/paths.conf" ]
    [ -f "$stage/etc/ca-bundle.crt" ]
}

@test "dry-run renders postgres, the seed and the default ports" {
    dry_run
    [ "$status" -eq 0 ]
    stage=$(printf '%s\n' "$output" | sed -n 's/^Dry run: rendering the configuration into //p')

    grep -q '^TINVEST_RUN_STORE=postgres$' "$stage/etc/config.env"
    grep -q '^TINVEST_API_PORT=18000$' "$stage/etc/config.env"
    grep -q '^TINVEST_CLICKHOUSE_PORT=18123$' "$stage/etc/config.env"
    grep -q '^TINVEST_DATABASE_URL=postgresql://tinvest:[0-9a-f]*@127.0.0.1:15432/tinvest$' "$stage/etc/config.env"
    grep -q '^PG_ENABLED=1$' "$stage/prefix/share/paths.conf"
    grep -q '^CH_TCP_PORT=19000$' "$stage/prefix/share/paths.conf"
    [ "$(stat -c '%a' "$stage/etc/config.env")" = "600" ]
}

@test "dry-run writes the ClickHouse password only as a sha256 hash in users.xml" {
    dry_run
    [ "$status" -eq 0 ]
    stage=$(printf '%s\n' "$output" | sed -n 's/^Dry run: rendering the configuration into //p')
    password=$(sed -n 's/^TINVEST_CLICKHOUSE_PASSWORD=//p' "$stage/etc/config.env")
    [ -n "$password" ]
    [ "${#password}" -eq 48 ]
    ! grep -q -- "$password" "$stage/etc/clickhouse/users.xml"
    grep -q '<password_sha256_hex>[0-9A-F]\{64\}</password_sha256_hex>' "$stage/etc/clickhouse/users.xml"
    # The `default` user must not exist: no passwordless localhost login.
    python3 - "$stage/etc/clickhouse/users.xml" <<'PY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
users = [user.tag for user in root.find("users")]
assert users == ["tinvest"], users
PY
}

@test "--no-postgres switches to the file store and skips PostgreSQL checks" {
    dry_run --no-postgres
    [ "$status" -eq 0 ]
    stage=$(printf '%s\n' "$output" | sed -n 's/^Dry run: rendering the configuration into //p')
    grep -q '^TINVEST_RUN_STORE=file$' "$stage/etc/config.env"
    grep -q '^TINVEST_DATABASE_URL=$' "$stage/etc/config.env"
    grep -q '^PG_ENABLED=0$' "$stage/prefix/share/paths.conf"
}

@test "--no-seed skips the seed preflight" {
    rm "$ARCHIVE/share/seed/manifest.json"
    dry_run --no-seed
    [ "$status" -eq 0 ]
}

@test "unknown flag is rejected" {
    run "$ARCHIVE/install.sh" --bogus
    [ "$status" -ne 0 ]
    [[ "$output" == *"Unknown option"* ]]
}

@test "--prefix / is rejected" {
    run "$ARCHIVE/install.sh" --dry-run --prefix /
    [ "$status" -ne 0 ]
    [[ "$output" == *"must not be /"* ]]
}

@test "a path with whitespace is rejected" {
    run "$ARCHIVE/install.sh" --dry-run --prefix "$WORK/with space"
    [ "$status" -ne 0 ]
    [[ "$output" == *"not allowed in an install path"* ]]
}

@test "--reseed without --force is rejected" {
    run "$ARCHIVE/install.sh" --dry-run --reseed
    [ "$status" -ne 0 ]
    [[ "$output" == *"--force"* ]]
}

@test "a busy ClickHouse port is reported with the flag hint" {
    port=18281
    python3 -m http.server "$port" --bind 127.0.0.1 >/dev/null 2>&1 &
    server=$!
    sleep 1
    dry_run --ch-http-port "$port"
    kill "$server" 2>/dev/null || true
    wait "$server" 2>/dev/null || true
    [ "$status" -ne 0 ]
    [[ "$output" == *"already in use"* ]]
    [[ "$output" == *"--ch-http-port"* ]]
}
