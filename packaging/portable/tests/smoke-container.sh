#!/usr/bin/env bash
#
# End-to-end smoke test, executed *inside* a distribution container.
#
# The container is started with `--network none`, so every download-free claim
# of the distribution is exercised for real:
#
#   * ./install.sh as an unprivileged user, then `tinvest` and `tinvest doctor`;
#   * the HTTP API answers /api/tickers with the 15 seed tickers;
#   * the ClickHouse password never reaches install.log, dist-info or users.xml;
#   * a second install keeps the generated secrets (idempotency);
#   * a busy ClickHouse port produces a readable error with the flag hint;
#   * with SMOKE_EXTRA=relocation, a second extraction in another directory
#     installs and runs on a different set of ports;
#   * ./uninstall.sh --purge --yes removes code, data and configuration.
#
# It is invoked by .github/workflows/release-linux.yml and can be run locally:
#
#   docker run --rm --network none -v "$PWD:/work" -w /work debian:10 \
#     bash -c 'useradd -m tester && chown -R tester /work &&
#              runuser -u tester -- env HOME=/home/tester \
#              /bin/bash /work/packaging/portable/tests/smoke-container.sh /work/dist'
#
# Environment:
#   SMOKE_FLAGS       extra install.sh flags ("--no-postgres")
#   SMOKE_EXTRA       space-separated extras: "relocation" (second directory),
#                     "file-mode" (informational), "bootstrap" (delete the
#                     bundled .venv so install.sh rebuilds it from vendor/wheels)
#   SMOKE_PATCH_DIR   development hook: overlay the working tree's scripts and
#                     templates on top of the extracted archive before running
#                     (CI leaves it unset, so the archive is tested as shipped)

set -Eeuo pipefail

DIST_DIR=${1:-/work/dist}
SMOKE_FLAGS=${SMOKE_FLAGS:-}
SMOKE_EXTRA=${SMOKE_EXTRA:-}
SMOKE_PATCH_DIR=${SMOKE_PATCH_DIR:-}

log() {
    printf 'smoke: %s\n' "$*"
}

fail() {
    printf 'smoke: FAIL: %s\n' "$*" >&2
    exit 1
}

HOME_DIR=${HOME:?HOME must be set}
[ -d "$DIST_DIR" ] || fail "no dist directory: $DIST_DIR"
TINVEST="$HOME_DIR/.local/bin/tinvest"
PREFIX="$HOME_DIR/.local/opt/tinvest"
DATA="$HOME_DIR/.local/share/tinvest"
ETC="$HOME_DIR/.config/tinvest"
VENV_PY="$PREFIX/app/.venv/bin/python"

ARCHIVE=$(find "$DIST_DIR" -maxdepth 1 -name 'tinvest-linux-x86_64-*.tar.gz' -print -quit)
[ -n "$ARCHIVE" ] || fail "no tinvest archive in $DIST_DIR"

WORK="$HOME_DIR/archive"
rm -rf "$WORK"
mkdir -p "$WORK"
tar -xzf "$ARCHIVE" -C "$WORK"
SRC="$WORK/tinvest-linux-x86_64"
[ -x "$SRC/install.sh" ] || fail "install.sh is not executable"

apply_patch_dir() {
    local target=$1
    if [ -n "$SMOKE_PATCH_DIR" ]; then
        log "overlaying $SMOKE_PATCH_DIR on $target (development mode)"
        cp -a "$SMOKE_PATCH_DIR/." "$target/"
        chmod +x "$target/install.sh" "$target/uninstall.sh" "$target/bin/tinvest"
    fi
}

apply_patch_dir "$SRC"

case " $SMOKE_EXTRA " in
    *" bootstrap "*)
        log "removing app/.venv to exercise the offline wheelhouse bootstrap"
        rm -rf "$SRC/app/.venv"
        ;;
esac

install_flags=()
if [ -n "$SMOKE_FLAGS" ]; then
    read -r -a install_flags <<<"$SMOKE_FLAGS"
fi

run_install() {
    if [ "${#install_flags[@]}" -gt 0 ]; then
        "$SRC/install.sh" --non-interactive "${install_flags[@]}"
    else
        "$SRC/install.sh" --non-interactive
    fi
}

# ---------------------------------------------------------------------------
log "installing $ARCHIVE (flags: ${SMOKE_FLAGS:-none})"
# ---------------------------------------------------------------------------
run_install 2>&1 | tee "$HOME_DIR/install-1.log"
[ -x "$TINVEST" ] || fail "launcher was not installed"
case " $SMOKE_EXTRA " in
    *" bootstrap "*)
        grep -q 'Virtualenv rebuilt and verified' "$HOME_DIR/install-1.log" ||
            fail "install.sh did not rebuild the deleted venv from vendor/wheels"
        ;;
esac

"$TINVEST" version
"$TINVEST" --help >/dev/null
test -f "$PREFIX/.installed" || fail "missing .installed marker"
test -L "$PREFIX/app/.env" || fail "app/.env is not a symlink"
test -L "$PREFIX/app/data" || fail "app/data is not a symlink"
test -L "$PREFIX/app/tinvest/results" || fail "app/tinvest/results is not a symlink"

# ---------------------------------------------------------------------------
log "doctor"
# ---------------------------------------------------------------------------
"$TINVEST" doctor 2>&1 | tee "$HOME_DIR/doctor-1.log"

# ---------------------------------------------------------------------------
log "secret hygiene"
# ---------------------------------------------------------------------------
password=$(sed -n 's/^TINVEST_CLICKHOUSE_PASSWORD=//p' "$ETC/config.env")
[ -n "$password" ] || fail "no ClickHouse password in config.env"
if grep -R -F -- "$password" "$DATA/logs/install.log" >/dev/null 2>&1; then
    fail "the ClickHouse password leaked into install.log"
fi
if grep -R -F -- "$password" "$SRC/dist-info" >/dev/null 2>&1; then
    fail "the ClickHouse password leaked into dist-info"
fi
if grep -F -- "$password" "$ETC/clickhouse/users.xml" >/dev/null 2>&1; then
    fail "the plaintext ClickHouse password is in users.xml"
fi
if grep -q '<password_sha256_hex></password_sha256_hex>' "$ETC/clickhouse/users.xml"; then
    fail "users.xml has an empty password hash"
fi
log "secrets are not leaked"

# ---------------------------------------------------------------------------
log "HTTP API and seeded tickers"
# ---------------------------------------------------------------------------
"$TINVEST" api >"$HOME_DIR/api.log" 2>&1 &
api_pid=$!
cleanup_api() {
    kill "$api_pid" 2>/dev/null || true
    wait "$api_pid" 2>/dev/null || true
}
trap cleanup_api EXIT

"$VENV_PY" - <<'PY'
import json
import time
import urllib.request

base = "http://127.0.0.1:18000"
deadline = time.time() + 90
last = None
while time.time() < deadline:
    try:
        with urllib.request.urlopen(base + "/api/health", timeout=2) as response:
            if response.status == 200:
                break
    except Exception as exc:  # noqa: BLE001 - the loop is the retry
        last = exc
        time.sleep(1)
else:
    raise SystemExit(f"API did not become healthy: {last!r}")
with urllib.request.urlopen(base + "/api/tickers", timeout=60) as response:
    rows = json.load(response)
print("api tickers:", len(rows))
assert len(rows) == 15, rows
PY
cleanup_api
trap - EXIT
"$TINVEST" stop

# ---------------------------------------------------------------------------
log "headless demo (no TTY)"
# ---------------------------------------------------------------------------
(
    cd "$PREFIX/app" || exit 1
    "$VENV_PY" -m tinvest.tui.cli --help >/dev/null
    "$VENV_PY" - <<'PY'
from tinvest.tui.demo import demo_run_experiment

payload = demo_run_experiment(experiment="distribution", token="", params={}, sample=None)
assert payload, "demo returned nothing"
print("demo payload keys:", len(payload))
PY
)

# ---------------------------------------------------------------------------
log "idempotent reinstall keeps secrets"
# ---------------------------------------------------------------------------
run_install >"$HOME_DIR/install-2.log" 2>&1
password_after=$(sed -n 's/^TINVEST_CLICKHOUSE_PASSWORD=//p' "$ETC/config.env")
[ "$password" = "$password_after" ] || fail "reinstall changed the ClickHouse password"
"$TINVEST" doctor >"$HOME_DIR/doctor-2.log" 2>&1
log "reinstall kept the secrets and passed doctor"

# ---------------------------------------------------------------------------
log "busy ClickHouse port gives a readable error"
# ---------------------------------------------------------------------------
"$TINVEST" stop
"$VENV_PY" -m http.server 18123 --bind 127.0.0.1 >"$HOME_DIR/busy.log" 2>&1 &
busy_pid=$!
sleep 2
if "$SRC/install.sh" --dry-run "${install_flags[@]}" >"$HOME_DIR/busy-install.log" 2>&1; then
    kill "$busy_pid" 2>/dev/null || true
    fail "install.sh --dry-run succeeded while port 18123 was busy"
fi
kill "$busy_pid" 2>/dev/null || true
wait "$busy_pid" 2>/dev/null || true
grep -q 'already in use' "$HOME_DIR/busy-install.log" || fail "no busy-port message"
grep -q -- '--ch-http-port' "$HOME_DIR/busy-install.log" || fail "no --ch-http-port hint"
log "busy port reported with a hint"

# ---------------------------------------------------------------------------
case " $SMOKE_EXTRA " in
*" relocation "*)

    log "relocation: a second extraction in another directory"
    other="$HOME_DIR/other"
    rm -rf "$other"
    mkdir -p "$other"
    tar -xzf "$ARCHIVE" -C "$other"
    other_src="$other/tinvest-linux-x86_64"
    apply_patch_dir "$other_src"
    "$other_src/install.sh" --non-interactive \
        --prefix "$HOME_DIR/opt-b" \
        --data-dir "$HOME_DIR/data-b" \
        --etc-dir "$HOME_DIR/config-b" \
        --bin-dir "$HOME_DIR/bin-b" \
        --api-port 18010 --pg-port 15442 \
        --ch-http-port 18133 --ch-tcp-port 19010 2>&1 | tee "$HOME_DIR/install-b.log"
    "$HOME_DIR/bin-b/tinvest" version
    "$HOME_DIR/bin-b/tinvest" doctor 2>&1 | tee "$HOME_DIR/doctor-b.log"
    "$HOME_DIR/bin-b/tinvest" stop
    "$other_src/uninstall.sh" --prefix "$HOME_DIR/opt-b" --purge --yes
    [ ! -e "$HOME_DIR/opt-b" ] || fail "relocated prefix was not removed"
    [ ! -e "$HOME_DIR/data-b" ] || fail "relocated data was not purged"
    log "relocation ok"
    ;;
esac

# ---------------------------------------------------------------------------
log "uninstall --purge --yes"
# ---------------------------------------------------------------------------
"$TINVEST" stop || true
"$SRC/uninstall.sh" --purge --yes
[ ! -e "$PREFIX" ] || fail "$PREFIX survived uninstall"
[ ! -e "$DATA" ] || fail "$DATA survived --purge"
[ ! -e "$ETC" ] || fail "$ETC survived --purge"
[ ! -e "$TINVEST" ] || fail "$TINVEST survived uninstall"
log "smoke OK"
