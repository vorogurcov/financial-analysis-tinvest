# shellcheck shell=bash
# shellcheck disable=SC2034  # PREFIX/DATA/ETC are consumed by the scripts that source this file
#
# Shared helpers for install.sh, uninstall.sh and bin/tinvest.
#
# Deliberately dependency-light: bash, coreutils and procps only. Every
# function here is safe to source without side effects, so bin/tinvest can load
# it on every invocation.
#
# The installed tree is described by three variables:
#   PREFIX  read-only code + runtime + vendor (replaced on upgrade)
#   DATA    mutable data (clickhouse, postgres, app state, logs, run)
#   ETC     configuration and secrets
# They are resolved by the caller before sourcing; bin/tinvest reads them from
# share/paths.conf, install.sh computes them from its flags.

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

#: Set by install.sh to a file path; every log line is mirrored there.
INSTALL_LOG=${INSTALL_LOG:-}

log() {
    printf '%s\n' "$*"
    if [ -n "$INSTALL_LOG" ]; then
        printf '%s [INFO] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >>"$INSTALL_LOG" 2>/dev/null || true
    fi
}

warn() {
    printf 'WARNING: %s\n' "$*" >&2
    if [ -n "$INSTALL_LOG" ]; then
        printf '%s [WARN] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >>"$INSTALL_LOG" 2>/dev/null || true
    fi
}

die() {
    printf 'ERROR: %s\n' "$*" >&2
    if [ -n "$INSTALL_LOG" ]; then
        printf '%s [ERROR] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*" >>"$INSTALL_LOG" 2>/dev/null || true
    fi
    exit 1
}

#: Abort without printing anything (set -e already prints the command).
fail() {
    exit 1
}

# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------

need_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

#: True when the script runs as root. PostgreSQL refuses to start as root, and
#: the whole distribution is user-mode, so install.sh refuses.
is_root() {
    [ "$(id -u)" -eq 0 ]
}

#: Free space in kilobytes on the filesystem that holds ``$1``.
disk_free_kb() {
    local line
    # shellcheck disable=SC2046  # df output is space separated on purpose
    set -- $(df -Pk "$1" 2>/dev/null | tail -n 1)
    [ "$#" -ge 4 ] || return 1
    printf '%s\n' "$4"
}

#: ``a >= b`` for dotted numeric versions such as ``2.28`` and ``2.39``.
version_ge() {
    local a=$1 b=$2
    local -a apart bpart
    local i ai bi
    IFS=. read -r -a apart <<<"$a"
    IFS=. read -r -a bpart <<<"$b"
    local n=${#apart[@]}
    [ ${#bpart[@]} -gt "$n" ] && n=${#bpart[@]}
    for ((i = 0; i < n; i++)); do
        ai=${apart[i]:-0}
        bi=${bpart[i]:-0}
        # Non-numeric suffixes (``2.28-1ubuntu1``) are reduced to their number.
        ai=${ai%%[!0-9]*}
        bi=${bi%%[!0-9]*}
        ai=${ai:-0}
        bi=${bi:-0}
        if ((10#$ai > 10#$bi)); then
            return 0
        fi
        if ((10#$ai < 10#$bi)); then
            return 1
        fi
    done
    return 0
}

#: ``glibc 2.39`` / ``2.39``, or an empty string when the version is unknown.
glibc_version() {
    local raw
    raw=$(getconf GNU_LIBC_VERSION 2>/dev/null || true)
    case $raw in
        "glibc "*) printf '%s\n' "${raw#glibc }" ;;
        *)
            raw=$(ldd --version 2>/dev/null | head -n 1 || true)
            case $raw in
                *[0-9].[0-9]*) printf '%s\n' "${raw##* }" ;;
                *) printf '\n' ;;
            esac
            ;;
    esac
}

#: Random lowercase hex of ``2 * bytes`` characters. Uses ``head`` and
#: ``sha256sum`` (both already required) instead of ``od``: a portable install
#: must survive a PATH where some tool named ``od`` is not coreutils.
genpass() {
    local bytes=${1:-24} hash
    hash=$(head -c 32 /dev/urandom | sha256sum | while read -r sum _; do printf '%s' "$sum"; done)
    printf '%s\n' "${hash:0:$((bytes * 2))}"
}

sha256_file() {
    sha256sum "$1" | while read -r sum _; do printf '%s\n' "$sum"; done
}

#: Read ``KEY=value`` from a dotenv file without executing it.
env_value() {
    local file=$1 key=$2 line
    [ -f "$file" ] || return 1
    while IFS= read -r line; do
        case $line in
            "$key="*) printf '%s\n' "${line#*=}"; return 0 ;;
        esac
    done <"$file"
    return 1
}

#: Replace the placeholder tokens ``@@NAME@@`` in ``$src`` with shell
#: variables of the same name and write the result to ``$dst``.
#:
#: Pure bash on purpose: envsubst is in gettext, not guaranteed to exist, and
#: sed replacement escaping for arbitrary paths is a footgun. Placeholders are
#: restricted to ``[A-Z0-9_]+``; an unknown placeholder renders as an empty
#: string (templates are validated by the installer tests).
render_template() {
    local src=$1 dst=$2 line key value
    [ -f "$src" ] || die "Template not found: $src"
    : >"$dst" || die "Cannot write $dst"
    while IFS= read -r line || [ -n "$line" ]; do
        while [[ $line =~ @@([A-Z0-9_]+)@@ ]]; do
            key=${BASH_REMATCH[1]}
            value=${!key-}
            line=${line%%"${BASH_REMATCH[0]}"*}${value}${line#*"${BASH_REMATCH[0]}"}
        done
        printf '%s\n' "$line" >>"$dst"
    done <"$src"
}

#: True when something listens on 127.0.0.1:$1 (bash /dev/tcp, no netstat).
port_open() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

#: TCP listening sockets, read from /proc/net/tcp (netstat/ss are not
#: guaranteed to be installed). Prints ``hex_port hex_local_address`` pairs.
#: Used by ``tinvest doctor`` to catch a service bound to a public interface.
#: IPv6 listeners are not reported: the distribution never configures one.
listening_sockets() {
    local file=/proc/net/tcp slot local_addr _remote state _rest
    [ -r "$file" ] || return 0
    while read -r slot local_addr _remote state _rest; do
        case $slot in
            *:) ;;
            *) continue ;;  # header or malformed line
        esac
        [ "$state" = "0A" ] || continue  # 0A = LISTEN
        printf '%s %s\n' "${local_addr##*:}" "${local_addr%%:*}"
    done <"$file"
}

#: True when a listener on ``$1`` (decimal port) is bound to 0.0.0.0.
listening_publicly() {
    local wanted addr port_hex
    wanted=$(printf '%04X' "$1")
    while read -r port_hex addr; do
        [ "$port_hex" = "$wanted" ] || continue
        case $addr in
            00000000) return 0 ;;
        esac
    done < <(listening_sockets)
    return 1
}

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

#: Load $PREFIX/share/paths.conf and, when present, $ETC/config.env.
#: Safe to call from the launcher; dies when the installation is incomplete.
config_load() {
    local paths="$PREFIX/share/paths.conf"
    [ -f "$paths" ] || die "Missing $paths. Run install.sh first."
    # shellcheck disable=SC1090
    . "$paths"
    if [ -f "$ETC/config.env" ]; then
        set -a
        # shellcheck disable=SC1091
        . "$ETC/config.env"
        set +a
    else
        warn "Missing $ETC/config.env. Run install.sh again."
    fi
    API_PORT=${TINVEST_API_PORT:-18000}
    PG_ENABLED=${PG_ENABLED:-0}
    PG_PORT=${PG_PORT:-15432}
    CH_TCP_PORT=${CH_TCP_PORT:-19000}
    CH_HOST=${TINVEST_CLICKHOUSE_HOST:-127.0.0.1}
    CH_HTTP_PORT=${TINVEST_CLICKHOUSE_PORT:-18123}
    CH_USER=${TINVEST_CLICKHOUSE_USER:-tinvest}
    CH_PASSWORD=${TINVEST_CLICKHOUSE_PASSWORD:-}
    CH_DB=${TINVEST_CLICKHOUSE_DB:-tinvest}
    PGDATA="$DATA/postgres/data"
    PG_BIN="$PREFIX/vendor/postgres/bin"
    VENV_PY="$PREFIX/app/.venv/bin/python"
    RUNTIME_PY="$PREFIX/runtime/bin/python3.12"
}

#: Export everything the application expects from a portable install.
app_env() {
    # libgomp (scikit-learn/scipy) lives in vendor/lib; libpq.so.5 comes with
    # the vendored PostgreSQL build and must be found by initdb/pg_ctl/psql.
    export LD_LIBRARY_PATH="$PREFIX/vendor/lib:$PREFIX/vendor/postgres/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export SSL_CERT_FILE="$ETC/ca-bundle.crt"
    export REQUESTS_CA_BUNDLE="$ETC/ca-bundle.crt"
    export GRPC_DEFAULT_SSL_ROOTS_FILE_PATH="$ETC/ca-bundle.crt"
    export MPLBACKEND="${MPLBACKEND:-Agg}"
    export PYTHONDONTWRITEBYTECODE=1
    export PATH="$PREFIX/app/.venv/bin:$PREFIX/runtime/bin:$PATH"
}

# ---------------------------------------------------------------------------
# ClickHouse
# ---------------------------------------------------------------------------

ch_pid_file() {
    printf '%s\n' "$DATA/run/clickhouse.pid"
}

ch_pid() {
    cat "$(ch_pid_file)" 2>/dev/null || true
}

#: True only when the recorded pid is alive. Used by install.sh's port check:
#: an unrelated listener on the ClickHouse port must not look like "ours".
ch_pid_alive() {
    local pid
    pid=$(ch_pid)
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

ch_is_running() {
    if ch_pid_alive; then
        return 0
    fi
    # No pid file (manually started server, or a daemon that has not written it
    # yet): fall back to the HTTP port. A stale pid file means "not running".
    if [ -z "$(ch_pid)" ] && port_open "${CH_HTTP_PORT:-18123}"; then
        return 0
    fi
    return 1
}

#: Run the bundled client. Credentials travel in CLICKHOUSE_* environment
#: variables so the password never shows up in ``ps`` output.
#:
#: Deliberately no --database: install.sh runs health checks before the
#: tinvest database exists (get_client() creates it during migrations), and
#: selecting a missing database makes even SELECT 1 fail. Every query in this
#: tree qualifies table names with ``${CH_DB}.`` instead.
ch_run() {
    CLICKHOUSE_HOST="$CH_HOST" \
        CLICKHOUSE_PORT="$CH_TCP_PORT" \
        CLICKHOUSE_USER="$CH_USER" \
        CLICKHOUSE_PASSWORD="$CH_PASSWORD" \
        "$PREFIX/vendor/clickhouse" client \
        --host "$CH_HOST" --port "$CH_TCP_PORT" --user "$CH_USER" "$@"
}

ch_query() {
    ch_run --query "$1"
}

#: Insert Native data from stdin into ``tinvest.<table>``.
ch_insert_native() {
    local table=$1
    ch_run --query "INSERT INTO \`$CH_DB\`.\`$table\` FORMAT Native"
}

ch_ping() {
    ch_run --query 'SELECT 1' >/dev/null 2>&1
}

ch_wait() {
    local timeout=${1:-60} waited=0
    while [ "$waited" -lt "$timeout" ]; do
        if ch_ping; then
            return 0
        fi
        # Abort early only when a pid file exists and its process is gone;
        # before the daemon writes the pid file we just keep polling.
        if [ "$waited" -ge 3 ] && [ -f "$(ch_pid_file)" ] && ! ch_pid_alive; then
            return 1
        fi
        sleep 1
        waited=$((waited + 1))
    done
    return 1
}

start_ch() {
    ch_is_running && return 0
    [ -x "$PREFIX/vendor/clickhouse" ] || die "ClickHouse binary missing: $PREFIX/vendor/clickhouse"
    [ -f "$ETC/clickhouse/config.xml" ] || die "ClickHouse config missing: $ETC/clickhouse/config.xml"
    log "Starting ClickHouse..."
    mkdir -p "$DATA/run"
    rm -f "$(ch_pid_file)"
    # --pid-file is a command-line option of the server; a <pid_file> element in
    # config.xml is not honoured and left ch_is_running blind during startup.
    "$PREFIX/vendor/clickhouse" server --config-file="$ETC/clickhouse/config.xml" \
        --daemon --pid-file="$(ch_pid_file)" ||
        die "ClickHouse failed to start; see $DATA/logs/clickhouse.err.log"
    if ! ch_wait 60; then
        warn "ClickHouse did not become ready (last log lines below)"
        if [ -f "$DATA/logs/clickhouse.err.log" ]; then
            tail -n 40 "$DATA/logs/clickhouse.err.log" >&2 || true
        fi
        if [ -f "$DATA/logs/clickhouse.log" ]; then
            tail -n 20 "$DATA/logs/clickhouse.log" >&2 || true
        fi
        return 1
    fi
    log "ClickHouse is up on 127.0.0.1:$CH_HTTP_PORT (http) / $CH_TCP_PORT (native)"
}

stop_ch() {
    if ! ch_is_running; then
        rm -f "$(ch_pid_file)"
        return 0
    fi
    log "Stopping ClickHouse..."
    # The server closes the connection while answering, so the client exits
    # with an error that carries no information; the pid check below decides.
    ch_run --query 'SYSTEM SHUTDOWN' >/dev/null 2>&1 || true
    local waited=0 pid
    while ch_is_running && [ "$waited" -lt 30 ]; do
        sleep 1
        waited=$((waited + 1))
    done
    if ch_is_running; then
        pid=$(ch_pid)
        warn "ClickHouse did not stop gracefully; sending SIGKILL to ${pid:-$CH_TCP_PORT}"
        if [ -n "$pid" ]; then
            kill -KILL "$pid" 2>/dev/null || true
        fi
        sleep 1
    fi
    rm -f "$(ch_pid_file)"
    return 0
}

# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------

pg_is_running() {
    [ -x "$PG_BIN/pg_ctl" ] || return 1
    "$PG_BIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1
}

start_pg() {
    [ "${PG_ENABLED:-0}" = "1" ] || return 0
    pg_is_running && return 0
    [ -f "$PGDATA/PG_VERSION" ] || die "PostgreSQL cluster missing at $PGDATA"
    [ -f "$ETC/postgres/postgresql.conf" ] || die "PostgreSQL config missing: $ETC/postgres/postgresql.conf"
    log "Starting PostgreSQL..."
    "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$DATA/logs/postgres.log" -w -t 60 \
        -o "-c config_file=$ETC/postgres/postgresql.conf" start ||
        die "PostgreSQL failed to start; see $DATA/logs/postgres.log"
    "$PG_BIN/pg_isready" -h 127.0.0.1 -p "$PG_PORT" -q ||
        die "PostgreSQL is not accepting connections on 127.0.0.1:$PG_PORT"
    log "PostgreSQL is up on 127.0.0.1:$PG_PORT"
}

stop_pg() {
    [ "${PG_ENABLED:-0}" = "1" ] || return 0
    pg_is_running || return 0
    log "Stopping PostgreSQL..."
    "$PG_BIN/pg_ctl" -D "$PGDATA" -m fast -w -t 60 stop
}

# ---------------------------------------------------------------------------
# Service bundles
# ---------------------------------------------------------------------------

ensure_services() {
    start_pg
    start_ch
}

stop_services() {
    stop_ch
    stop_pg
}

#: Apply pending ClickHouse migrations with the application's own code.
#: ``get_client()`` creates the database, ``ensure_schema()`` is idempotent.
ensure_schema_ch() {
    [ -x "$VENV_PY" ] || die "Virtualenv python missing: $VENV_PY"
    [ -n "${TINVEST_CLICKHOUSE_HOST:-}" ] || die "TINVEST_CLICKHOUSE_HOST is empty; cannot migrate ClickHouse"
    (
        cd "$PREFIX/app" || die "Cannot cd to $PREFIX/app"
        "$VENV_PY" -c 'from tinvest.clickhouse.client import get_client
from tinvest.clickhouse.migrate import ensure_schema
ensure_schema(get_client())'
    )
}
