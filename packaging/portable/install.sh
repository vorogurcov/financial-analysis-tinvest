#!/usr/bin/env bash
# shellcheck disable=SC2034
#
# Portable, user-mode installer for tinvest (Linux x86_64).
#
#   tar xzf tinvest-linux-x86_64.tar.gz
#   cd tinvest-linux-x86_64
#   ./install.sh            # no sudo, no systemd, no network
#   tinvest                 # TUI
#
# The archive is self-contained: a pinned CPython runtime, the application's
# prebuilt virtualenv and wheelhouse, ClickHouse and a source-built PostgreSQL.
# Only the user's home is touched: $PREFIX (code), $DATA (data), $ETC (config),
# $BIN (the `tinvest` launcher).
#
# Idempotent: re-running replaces $PREFIX, keeps $DATA and $ETC (and therefore
# the token and database passwords), and reuses them unless --force-secrets.

set -Eeuo pipefail
# SC2034 is disabled for the whole file: several globals (TOKEN, RUN_STORE,
# CH_PASSWORD_*) are consumed by render_template through ${!name} inside
# lib/common.sh, which shellcheck cannot follow.
unset CDPATH

SRC_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

# shellcheck source=lib/common.sh
. "$SRC_DIR/lib/common.sh"
# shellcheck source=lib/seed.sh
. "$SRC_DIR/lib/seed.sh"

APP_ID=tinvest

#: t-tech-investments lives only in the T-Bank package index. The offline path
#: never needs this URL; --online does, and so does the CI wheelhouse job.
TBANK_INDEX="https://opensource.tbank.ru/api/v4/projects/238/packages/pypi/simple"
PYPI_INDEX="https://pypi.org/simple"

# ---------------------------------------------------------------------------
# Defaults (see plans/distribution.md §1 and §7)
# ---------------------------------------------------------------------------
PREFIX="${HOME}/.local/opt/${APP_ID}"
DATA="${XDG_DATA_HOME:-${HOME}/.local/share}/${APP_ID}"
ETC="${XDG_CONFIG_HOME:-${HOME}/.config}/${APP_ID}"
BIN="${HOME}/.local/bin"

API_PORT=18000
PG_PORT=15432
CH_HTTP_PORT=18123
CH_TCP_PORT=19000

RUN_STORE=postgres
PG_ENABLED=1
SEED=1
RESEED=0
FORCE=0
FORCE_SECRETS=0
DRY_RUN=0
ONLINE=0
DROP_WHEELS=0
NON_INTERACTIVE=0

STORE_EXPLICIT=0
PORTS_EXPLICIT=0

# Derived below; declared here so `set -u` is happy in the trap.
STAGE=""
SWAPPED=0
INSTALL_LOG=""
CH_USER=tinvest
CH_DB=tinvest
CH_PASSWORD=""
CH_PASSWORD_SHA256=""
PG_PASSWORD=""
TOKEN=""
DATABASE_URL=""

usage() {
    cat <<'EOF'
Portable tinvest installer (user-mode, Linux x86_64).

Usage: ./install.sh [options]

Directories (defaults follow the XDG layout):
  --prefix DIR       code, runtime and vendor   (~/.local/opt/tinvest)
  --data-dir DIR     mutable data               (~/.local/share/tinvest)
  --etc-dir DIR      configuration and secrets  (~/.config/tinvest)
  --bin-dir DIR      launcher symlink           (~/.local/bin)

Ports (loopback only; non-system ports leave room for docker compose):
  --api-port N       HTTP API                   18000
  --pg-port N        PostgreSQL                 15432
  --ch-http-port N   ClickHouse HTTP            18123
  --ch-tcp-port N    ClickHouse native          19000

Services and data:
  --no-postgres      file-backed run history; no initdb, no PostgreSQL
  --no-seed          do not import the bundled default portfolio
  --reseed           drop the ClickHouse database and re-import the seed
                     (requires --force)
  --drop-wheels      delete vendor/wheels after a successful install

Behaviour:
  --force            allow installing over a directory without .installed,
                     required for --reseed
  --force-secrets    regenerate database passwords (keeps the token)
  --dry-run          render every config into a temp dir and exit; writes
                     nothing outside the temp dir
  --online           emergency fallback: rebuild the venv from the network
                     instead of the offline wheelhouse
  --non-interactive  never prompt (currently nothing prompts)
  -h, --help         this text

After installing:
  tinvest            start services and the TUI
  tinvest api        start services and the HTTP API
  tinvest doctor     verify the installation
EOF
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

need_value() {
    [ "$#" -ge 2 ] || die "Option $1 requires a value"
}

parse_args() {
    while [ "$#" -gt 0 ]; do
        case $1 in
            --prefix)
                need_value "$@"
                PREFIX=$2
                shift 2
                ;;
            --prefix=*) PREFIX=${1#*=}; shift ;;
            --data-dir)
                need_value "$@"
                DATA=$2
                shift 2
                ;;
            --data-dir=*) DATA=${1#*=}; shift ;;
            --etc-dir)
                need_value "$@"
                ETC=$2
                shift 2
                ;;
            --etc-dir=*) ETC=${1#*=}; shift ;;
            --bin-dir)
                need_value "$@"
                BIN=$2
                shift 2
                ;;
            --bin-dir=*) BIN=${1#*=}; shift ;;
            --api-port)
                need_value "$@"
                API_PORT=$2
                PORTS_EXPLICIT=1
                shift 2
                ;;
            --api-port=*) API_PORT=${1#*=}; PORTS_EXPLICIT=1; shift ;;
            --pg-port)
                need_value "$@"
                PG_PORT=$2
                PORTS_EXPLICIT=1
                shift 2
                ;;
            --pg-port=*) PG_PORT=${1#*=}; PORTS_EXPLICIT=1; shift ;;
            --ch-http-port)
                need_value "$@"
                CH_HTTP_PORT=$2
                PORTS_EXPLICIT=1
                shift 2
                ;;
            --ch-http-port=*) CH_HTTP_PORT=${1#*=}; PORTS_EXPLICIT=1; shift ;;
            --ch-tcp-port)
                need_value "$@"
                CH_TCP_PORT=$2
                PORTS_EXPLICIT=1
                shift 2
                ;;
            --ch-tcp-port=*) CH_TCP_PORT=${1#*=}; PORTS_EXPLICIT=1; shift ;;
            --no-postgres) PG_ENABLED=0; RUN_STORE="file"; STORE_EXPLICIT=1; shift ;;
            --no-seed) SEED=0; shift ;;
            --reseed) RESEED=1; shift ;;
            --force) FORCE=1; shift ;;
            --force-secrets) FORCE_SECRETS=1; shift ;;
            --dry-run) DRY_RUN=1; shift ;;
            --online) ONLINE=1; shift ;;
            --drop-wheels) DROP_WHEELS=1; shift ;;
            --non-interactive) NON_INTERACTIVE=1; shift ;;  # accepted for scripts; nothing prompts
            -h | --help)
                usage
                exit 0
                ;;
            *)
                usage >&2
                die "Unknown option: $1"
                ;;
        esac
    done
}

# ---------------------------------------------------------------------------
# Path and port validation
# ---------------------------------------------------------------------------

normalize_path() {
    local value=$1 tilde='~'
    if [ "$value" = "$tilde" ]; then
        value=$HOME
    elif [ "${value:0:2}" = "${tilde}/" ]; then
        value="${HOME}/${value:2}"
    fi
    case $value in
        /*) ;;
        *) die "Path must be absolute (after ~ expansion): $value" ;;
    esac
    while [ "${value%/}" != "$value" ] && [ "$value" != "/" ]; do
        value=${value%/}
    done
    printf '%s\n' "$value"
}

#: The rendered paths.conf and config.env are sourced by the launcher, so a
#: path with shell metacharacters would be a code-injection vector. Restrict
#: them to a conservative whitelist instead of quoting (dotenv has no quoting).
validate_path_chars() {
    local name=$1 value=$2
    case $value in
        *[!A-Za-z0-9._/+@%:=,-]*)
            die "$name contains characters that are not allowed in an install path: $value (allowed: letters, digits, . _ / + @ % : = , -)"
            ;;
    esac
}

validate_layout() {
    PREFIX=$(normalize_path "$PREFIX")
    DATA=$(normalize_path "$DATA")
    ETC=$(normalize_path "$ETC")
    BIN=$(normalize_path "$BIN")

    validate_path_chars PREFIX "$PREFIX"
    validate_path_chars DATA "$DATA"
    validate_path_chars ETC "$ETC"
    validate_path_chars BIN "$BIN"

    [ "$PREFIX" != "/" ] || die "--prefix must not be /"
    [ "$PREFIX" != "$HOME" ] || die "--prefix must not be the home directory"
    [ "$PREFIX" != "$HOME/.local" ] || die "--prefix must not be ~/.local"
    [ "$PREFIX" != "$HOME/.local/share" ] || die "--prefix must not be ~/.local/share"
    [ "$PREFIX" != "$SRC_DIR" ] || die "--prefix must not be the unpacked archive"

    local directory
    for directory in "$DATA" "$ETC" "$BIN"; do
        case $directory in
            "$PREFIX"/*) die "--prefix ($PREFIX) must not contain $directory" ;;
        esac
        case $PREFIX in
            "$directory"/*) die "$PREFIX must not be inside $directory" ;;
        esac
    done

    [ "$DATA" != "$ETC" ] || die "--data-dir and --etc-dir must differ"
}

validate_ports() {
    local port
    for port in "$API_PORT" "$PG_PORT" "$CH_HTTP_PORT" "$CH_TCP_PORT"; do
        case $port in
            '' | *[!0-9]*) die "Port is not a number: $port" ;;
        esac
        if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
            die "Port out of range: $port"
        fi
    done
    local -a ports=("$API_PORT" "$PG_PORT" "$CH_HTTP_PORT" "$CH_TCP_PORT")
    local names=(API PostgreSQL ClickHouse-http ClickHouse-native)
    local i j
    for ((i = 0; i < ${#ports[@]}; i++)); do
        for ((j = i + 1; j < ${#ports[@]}; j++)); do
            if [ "${ports[i]}" = "${ports[j]}" ]; then
                die "Port ${ports[i]} is assigned to both ${names[i]} and ${names[j]}; ports must be distinct"
            fi
        done
    done
}

#: True when the listening socket on $1 belongs to this installation.
port_is_ours() {
    local port=$1
    case $port in
        "$PG_PORT")
            [ "$PG_ENABLED" = "1" ] && pg_is_running && return 0
            ;;
        "$CH_HTTP_PORT" | "$CH_TCP_PORT")
            if [ "${DATA:-}" != "" ]; then
                # pid first; an authenticated ping covers a server whose pid
                # file is gone (older install or a manual start).
                ch_pid_alive || ch_ping
                return $?
            fi
            ;;
    esac
    return 1
}

check_ports() {
    local entry label port
    for entry in "API:$API_PORT:--api-port" "PostgreSQL:$PG_PORT:--pg-port" \
        "ClickHouse HTTP:$CH_HTTP_PORT:--ch-http-port" "ClickHouse native:$CH_TCP_PORT:--ch-tcp-port"; do
        label=${entry%%:*}
        port=${entry#*:}
        port=${port%%:*}
        if [ "$PG_ENABLED" != "1" ] && [ "$port" = "$PG_PORT" ]; then
            continue  # PostgreSQL is disabled, its port is not ours to check
        fi
        if port_open "$port" && ! port_is_ours "$port"; then
            die "$label port $port is already in use. Pick another one with ${entry##*:} N (or stop the process that owns it)."
        fi
    done
}

# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------

nearest_existing_dir() {
    local probe=$1 parent
    while [ ! -d "$probe" ]; do
        parent=$(dirname "$probe")
        [ "$parent" != "$probe" ] || break
        probe=$parent
    done
    printf '%s\n' "$probe"
}

ensure_creatable() {
    local dir=$1 probe
    probe=$(nearest_existing_dir "$dir")
    [ -d "$probe" ] || die "No existing parent directory for $dir"
    [ -w "$probe" ] || die "Cannot create $dir: $probe is not writable"
    [ -x "$probe" ] || die "Cannot traverse $probe"
}

preflight() {
    need_cmd cp
    need_cmd mv
    need_cmd rm
    need_cmd mkdir
    need_cmd ln
    need_cmd chmod
    need_cmd sed
    need_cmd gzip
    need_cmd sha256sum
    need_cmd head
    need_cmd df
    need_cmd tail
    need_cmd mktemp
    need_cmd sleep
    need_cmd readlink

    if is_root; then
        die "Do not run this installer as root. Everything is installed under your home; PostgreSQL also refuses to run as root."
    fi

    local machine
    machine=$(uname -m)
    [ "$machine" = "x86_64" ] || die "Unsupported architecture: $machine (only x86_64 is packaged)"

    local glibc
    glibc=$(glibc_version)
    [ -n "$glibc" ] || die "Cannot detect the glibc version (getconf/ldd are missing)"
    version_ge "$glibc" 2.28 || die "glibc $glibc is too old: the bundled wheels require glibc >= 2.28 (Debian 10+, Ubuntu 20.04+, RHEL 8+)"

    [ -x "$SRC_DIR/runtime/bin/python3.12" ] || die "Archive is incomplete: runtime/bin/python3.12 is missing"
    [ -x "$SRC_DIR/runtime/bin/uv" ] || die "Archive is incomplete: runtime/bin/uv is missing"
    [ -x "$SRC_DIR/vendor/clickhouse" ] || die "Archive is incomplete: vendor/clickhouse is missing"
    [ -f "$SRC_DIR/app/pyproject.toml" ] || die "Archive is incomplete: app/pyproject.toml is missing"
    [ -f "$SRC_DIR/app/uv.lock" ] || die "Archive is incomplete: app/uv.lock is missing"
    [ -d "$SRC_DIR/app/tinvest" ] || die "Archive is incomplete: app/tinvest/ is missing"
    [ -d "$SRC_DIR/vendor/wheels" ] || die "Archive is incomplete: vendor/wheels/ is missing"
    [ -d "$SRC_DIR/vendor/lib" ] || die "Archive is incomplete: vendor/lib/ is missing"
    [ -f "$SRC_DIR/share/templates/config.env.in" ] || die "Archive is incomplete: share/templates/ is missing"

    if [ "$SEED" = "1" ]; then
        [ -f "$SRC_DIR/share/seed/manifest.json" ] || die "Archive is incomplete: share/seed/manifest.json is missing (or use --no-seed)"
    fi

    if [ "$PG_ENABLED" = "1" ]; then
        local binary
        for binary in initdb pg_ctl psql pg_isready createdb; do
            [ -x "$SRC_DIR/vendor/postgres/bin/$binary" ] || die "Archive is incomplete: vendor/postgres/bin/$binary is missing (or use --no-postgres)"
        done
        [ -d "$SRC_DIR/vendor/postgres/share" ] || die "Archive is incomplete: vendor/postgres/share/ is missing (initdb needs it)"
    fi

    if [ "$RESEED" = "1" ] && [ "$FORCE" != "1" ]; then
        die "--reseed deletes the ClickHouse database; re-run with --reseed --force"
    fi

    ensure_creatable "$PREFIX"
    ensure_creatable "$DATA"
    ensure_creatable "$ETC"
    ensure_creatable "$BIN"

    if [ -e "$PREFIX" ] && [ -f "$PREFIX/.installed" ] && [ ! -d "$PREFIX/app" ]; then
        die "$PREFIX looks like a broken installation. Move it away and re-run."
    fi
    if [ -e "$PREFIX" ] && [ ! -f "$PREFIX/.installed" ] && [ "$FORCE" != "1" ]; then
        die "$PREFIX already exists and is not a tinvest installation. Use --force to replace it."
    fi

    local need_kb
    if [ -d "$PREFIX" ]; then
        need_kb=$((6 * 1024 * 1024))
    else
        need_kb=$((4 * 1024 * 1024))
    fi
    local parent avail
    parent=$(nearest_existing_dir "$(dirname "$PREFIX")")
    avail=$(disk_free_kb "$parent" || true)
    case ${avail:-} in
        '' | *[!0-9]*) warn "Cannot determine free space for $parent; skipping the disk check" ;;
        *)
            [ "$avail" -ge "$need_kb" ] || die "Not enough free space in $parent: ${avail} KB available, ${need_kb} KB required"
            ;;
    esac
}

# ---------------------------------------------------------------------------
# Secrets and configuration
# ---------------------------------------------------------------------------

parse_dsn_password() {
    local dsn=$1 rest
    case $dsn in
        postgresql://*@*) ;;
        *) return 0 ;;
    esac
    rest=${dsn#postgresql://}
    rest=${rest%%@*}
    case $rest in
        *:*) printf '%s\n' "${rest#*:}" ;;
    esac
}

parse_dsn_port() {
    local dsn=$1 rest
    case $dsn in
        postgresql://*@*/*) ;;
        *) return 0 ;;
    esac
    rest=${dsn#*@}
    rest=${rest%%/*}
    case $rest in
        *:*) printf '%s\n' "${rest##*:}" ;;
    esac
}

#: Reuse secrets/ports from an existing config.env (upgrade) and fill the rest.
init_secrets() {
    local config="$ETC/config.env"
    local old_ch_password="" old_token="" old_dsn="" old_store="" old_api_port="" old_ch_http_port=""
    local old_paths="$PREFIX/share/paths.conf"
    local old_ch_tcp_port="" old_pg_port=""

    if [ -f "$config" ] && [ "$FORCE_SECRETS" != "1" ]; then
        old_ch_password=$(env_value "$config" TINVEST_CLICKHOUSE_PASSWORD || true)
        old_token=$(env_value "$config" TINVEST_TOKEN || true)
        old_dsn=$(env_value "$config" TINVEST_DATABASE_URL || true)
        old_store=$(env_value "$config" TINVEST_RUN_STORE || true)
        old_api_port=$(env_value "$config" TINVEST_API_PORT || true)
        old_ch_http_port=$(env_value "$config" TINVEST_CLICKHOUSE_PORT || true)
        if [ -f "$old_paths" ]; then
            old_ch_tcp_port=$(env_value "$old_paths" CH_TCP_PORT || true)
            old_pg_port=$(env_value "$old_paths" PG_PORT || true)
        fi
        [ -n "$old_pg_port" ] || old_pg_port=$(parse_dsn_port "$old_dsn" || true)
    fi

    CH_PASSWORD=$old_ch_password
    TOKEN=$old_token
    PG_PASSWORD=$(parse_dsn_password "$old_dsn" || true)

    if [ "$STORE_EXPLICIT" != "1" ] && [ -n "$old_store" ]; then
        case $old_store in
            file) RUN_STORE="file"; PG_ENABLED=0 ;;
            postgres) RUN_STORE=postgres; PG_ENABLED=1 ;;
        esac
    fi
    if [ "$PG_ENABLED" != "1" ]; then
        RUN_STORE="file"
    fi

    # Existing ports win: an upgrade must not silently move a running service
    # to another port. An explicit flag is therefore a warning, not an order.
    if [ "$PORTS_EXPLICIT" = "1" ]; then
        local reuse_api=$old_api_port reuse_pg=$old_pg_port reuse_http=$old_ch_http_port reuse_tcp=$old_ch_tcp_port
        if [ -n "$reuse_api" ] && [ "$reuse_api" != "$API_PORT" ]; then
            warn "Keeping the installed API port $reuse_api (requested $API_PORT); remove $ETC/config.env or use --force-secrets to change it"
            API_PORT=$reuse_api
        fi
        if [ -n "$reuse_pg" ] && [ "$reuse_pg" != "$PG_PORT" ]; then
            warn "Keeping the installed PostgreSQL port $reuse_pg (requested $PG_PORT)"
            PG_PORT=$reuse_pg
        fi
        if [ -n "$reuse_http" ] && [ "$reuse_http" != "$CH_HTTP_PORT" ]; then
            warn "Keeping the installed ClickHouse HTTP port $reuse_http (requested $CH_HTTP_PORT)"
            CH_HTTP_PORT=$reuse_http
        fi
        if [ -n "$reuse_tcp" ] && [ "$reuse_tcp" != "$CH_TCP_PORT" ]; then
            warn "Keeping the installed ClickHouse native port $reuse_tcp (requested $CH_TCP_PORT)"
            CH_TCP_PORT=$reuse_tcp
        fi
    else
        [ -n "$old_api_port" ] && API_PORT=$old_api_port
        [ -n "$old_pg_port" ] && PG_PORT=$old_pg_port
        [ -n "$old_ch_http_port" ] && CH_HTTP_PORT=$old_ch_http_port
        [ -n "$old_ch_tcp_port" ] && CH_TCP_PORT=$old_ch_tcp_port
    fi

    [ -n "$CH_PASSWORD" ] || CH_PASSWORD=$(genpass 24)
    CH_PASSWORD_SHA256=$(printf '%s' "$CH_PASSWORD" | sha256sum | while read -r sum _; do printf '%s' "$sum"; done | tr '[:lower:]' '[:upper:]')

    if [ "$PG_ENABLED" = "1" ]; then
        [ -n "$PG_PASSWORD" ] || PG_PASSWORD=$(genpass 24)
        DATABASE_URL="postgresql://tinvest:${PG_PASSWORD}@127.0.0.1:${PG_PORT}/tinvest"
    else
        PG_PASSWORD=""
        DATABASE_URL=""
    fi
}

#: $1 = config directory, $2 = prefix directory (the real install or a
#: temporary dry-run tree). Secrets are read from the global variables above.
render_configs() {
    local config_dir=$1 prefix_dir=$2 templates="$SRC_DIR/share/templates"
    mkdir -p "$config_dir/clickhouse" "$config_dir/postgres" "$prefix_dir/share"
    chmod 700 "$config_dir"

    render_template "$templates/config.env.in" "$config_dir/config.env"
    chmod 600 "$config_dir/config.env"

    render_template "$templates/clickhouse-config.xml.in" "$config_dir/clickhouse/config.xml"
    render_template "$templates/clickhouse-users.xml.in" "$config_dir/clickhouse/users.xml"
    render_template "$templates/postgresql.conf.in" "$config_dir/postgres/postgresql.conf"
    render_template "$templates/pg_hba.conf.in" "$config_dir/postgres/pg_hba.conf"
    render_template "$templates/paths.conf.in" "$prefix_dir/share/paths.conf"

    build_ca_bundle "$config_dir"

    grep -q "^TINVEST_CLICKHOUSE_PORT=${CH_HTTP_PORT}$" "$config_dir/config.env" ||
        die "Internal error: config.env did not render the ClickHouse port"
    grep -q "^TINVEST_CLICKHOUSE_PASSWORD=${CH_PASSWORD}$" "$config_dir/config.env" ||
        die "Internal error: config.env did not render the ClickHouse password"
}

build_ca_bundle() {
    local config_dir=$1 output="$1/ca-bundle.crt" candidate cert found=0
    : >"$output"
    for candidate in /etc/ssl/certs/ca-certificates.crt /etc/pki/tls/certs/ca-bundle.crt; do
        if [ -f "$candidate" ]; then
            cat "$candidate" >>"$output"
            found=1
            break
        fi
    done
    for cert in "$SRC_DIR"/vendor/certs/*.crt; do
        [ -f "$cert" ] || continue
        printf '\n' >>"$output"
        cat "$cert" >>"$output"
        found=1
    done
    [ "$found" = "1" ] || warn "No CA bundle found; HTTPS requests may fail until $output is filled"
    chmod 644 "$output"
}

#: Make the fresh config.env part of this process' environment: the app code
#: reads TINVEST_* and the seed helpers use the same values.
load_rendered_config() {
    set -a
    # shellcheck disable=SC1091
    . "$ETC/config.env"
    set +a
    app_env
}

# ---------------------------------------------------------------------------
# Prefix swap
# ---------------------------------------------------------------------------

stop_existing_services() {
    if [ -x "$PREFIX/bin/tinvest" ] && [ -f "$PREFIX/share/paths.conf" ]; then
        log "Stopping services of the existing installation..."
        "$PREFIX/bin/tinvest" stop || warn "Could not stop the previous installation cleanly; continuing"
    fi
}

build_stage() {
    local parent
    parent=$(dirname "$PREFIX")
    mkdir -p "$parent"
    STAGE=$(mktemp -d "$parent/.tinvest-install.XXXXXX") || die "Cannot create a staging directory in $parent"
    log "Copying the distribution to $STAGE..."
    cp -a "$SRC_DIR/." "$STAGE/" || die "Cannot copy $SRC_DIR to $STAGE"
    printf 'installed_at=%s\nversion=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$(archive_version)" >"$STAGE/.installed"
}

swap_prefix() {
    if [ -e "$PREFIX.old" ]; then
        die "$PREFIX.old already exists; remove it and re-run"
    fi
    stop_existing_services
    if [ -e "$PREFIX" ]; then
        log "Replacing $PREFIX (data and config are kept)"
        mv "$PREFIX" "$PREFIX.old" || die "Cannot move $PREFIX to $PREFIX.old"
    fi
    mv "$STAGE" "$PREFIX" || die "Cannot move $STAGE to $PREFIX"
    STAGE=""
    SWAPPED=1
}

archive_version() {
    local manifest="$SRC_DIR/dist-info/manifest.json"
    if [ -f "$manifest" ]; then
        sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$manifest" | head -n 1
        return 0
    fi
    sed -n 's/^version[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$SRC_DIR/app/pyproject.toml" | head -n 1
}

link_app_paths() {
    rm -f "$PREFIX/app/.env"
    rm -rf "$PREFIX/app/data"
    rm -rf "$PREFIX/app/tinvest/results"
    ln -s "$ETC/config.env" "$PREFIX/app/.env" || die "Cannot link app/.env"
    ln -s "$DATA/app-data" "$PREFIX/app/data" || die "Cannot link app/data"
    ln -s "$DATA/app-data/results" "$PREFIX/app/tinvest/results" || die "Cannot link app/tinvest/results"
}

# ---------------------------------------------------------------------------
# Virtualenv
# ---------------------------------------------------------------------------

#: Rewrite the archive's prebuilt venv so it points at $PREFIX/runtime/bin.
#: uv's --relocatable keeps an absolute symlink and an absolute ``home`` in
#: pyvenv.cfg when the base interpreter itself moved; two edits are enough
#: because only ``python -m ...`` is used, never the console scripts.
fix_venv() {
    local venv="$PREFIX/app/.venv" cfg="$PREFIX/app/.venv/pyvenv.cfg"
    [ -d "$venv" ] || return 1
    [ -f "$cfg" ] || return 1
    [ -x "$PREFIX/runtime/bin/python3.12" ] || return 1

    ln -sfn ../../../runtime/bin/python3.12 "$venv/bin/python" || return 1
    sed -i "s|^home = .*|home = $PREFIX/runtime/bin|" "$cfg" || return 1
    if grep -q '^executable = ' "$cfg"; then
        sed -i "s|^executable = .*|executable = $PREFIX/runtime/bin/python3.12|" "$cfg" || return 1
    fi
    [ -x "$venv/bin/python" ] || return 1
    local version
    version=$("$venv/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || return 1
    [ "$version" = "3.12" ] || return 1
    (
        cd "$PREFIX/app" || exit 1
        "$venv/bin/python" -c 'import tinvest, sklearn, textual, pandas, clickhouse_connect' >/dev/null 2>&1
    )
}

bootstrap_venv() {
    local uv="$PREFIX/runtime/bin/uv" py="$PREFIX/runtime/bin/python3.12"
    [ -x "$uv" ] || die "Cannot rebuild the venv: $uv is missing"
    [ -x "$py" ] || die "Cannot rebuild the venv: $py is missing"
    log "Rebuilding the virtualenv with uv..."
    rm -rf "$PREFIX/app/.venv"
    (
        cd "$PREFIX/app" || exit 1
        UV_CACHE_DIR="$PREFIX/.uv-cache" UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
            "$uv" venv --python "$py" .venv
    ) || die "uv venv failed"
    if [ "$ONLINE" = "1" ]; then
        log "Installing dependencies from the network (--online)..."
        (
            cd "$PREFIX/app" || exit 1
            UV_CACHE_DIR="$PREFIX/.uv-cache" UV_SYSTEM_CERTS=1 \
                "$uv" pip install --python .venv/bin/python \
                --index-url "$PYPI_INDEX" --extra-index-url "$TBANK_INDEX" \
                -r "$PREFIX/share/requirements.txt"
        ) || die "Online dependency install failed"
    else
        [ -f "$PREFIX/share/requirements.txt" ] || die "share/requirements.txt is missing; cannot bootstrap offline"
        [ -d "$PREFIX/vendor/wheels" ] || die "vendor/wheels is missing; cannot bootstrap offline (or use --online)"
        log "Installing dependencies from the offline wheelhouse..."
        (
            cd "$PREFIX/app" || exit 1
            UV_CACHE_DIR="$PREFIX/.uv-cache" \
                "$uv" pip install --python .venv/bin/python \
                --no-index --find-links "$PREFIX/vendor/wheels" \
                --require-hashes -r "$PREFIX/share/requirements.txt"
        ) || die "Offline dependency install failed"
    fi
}

prepare_venv() {
    export_app_env
    if fix_venv; then
        log "Virtualenv OK"
        return 0
    fi
    warn "The bundled virtualenv did not survive relocation; rebuilding it"
    bootstrap_venv
    fix_venv || die "The rebuilt virtualenv cannot import tinvest, sklearn and textual"
    log "Virtualenv rebuilt and verified"
}

# ---------------------------------------------------------------------------
# Services and data
# ---------------------------------------------------------------------------

export_app_env() {
    app_env
    PG_BIN="$PREFIX/vendor/postgres/bin"
    PGDATA="$DATA/postgres/data"
    VENV_PY="$PREFIX/app/.venv/bin/python"
    RUNTIME_PY="$PREFIX/runtime/bin/python3.12"
}

init_pg() {
    [ "$PG_ENABLED" = "1" ] || return 0
    if [ -f "$PGDATA/PG_VERSION" ]; then
        log "PostgreSQL cluster already exists: $PGDATA"
        return 0
    fi
    mkdir -p "$PGDATA"
    chmod 700 "$PGDATA"
    local pwfile
    pwfile=$(mktemp "$DATA/run/.pgpass.XXXXXX") || die "Cannot create a password file in $DATA/run"
    printf '%s\n' "$PG_PASSWORD" >"$pwfile"
    chmod 600 "$pwfile"
    log "Running initdb..."
    if ! "$PG_BIN/initdb" -D "$PGDATA" -U tinvest --pwfile="$pwfile" \
        --auth-local=trust --auth-host=scram-sha-256 \
        --locale=C --encoding=UTF8 --no-instructions >/dev/null; then
        rm -f "$pwfile"
        die "initdb failed"
    fi
    rm -f "$pwfile"
}

ensure_pg_database() {
    [ "$PG_ENABLED" = "1" ] || return 0
    "$PG_BIN/pg_isready" -h 127.0.0.1 -p "$PG_PORT" -q ||
        die "PostgreSQL is not ready on 127.0.0.1:$PG_PORT"
    local exists
    exists=$("$PG_BIN/psql" -h "$DATA/run" -p "$PG_PORT" -U tinvest -d postgres -tAc \
        "SELECT 1 FROM pg_database WHERE datname = 'tinvest'" || true)
    if [ "$exists" != "1" ]; then
        log "Creating database 'tinvest'..."
        "$PG_BIN/createdb" -h "$DATA/run" -p "$PG_PORT" -U tinvest tinvest || die "createdb failed"
    fi
}

create_dirs() {
    umask 077
    mkdir -p "$DATA/clickhouse/data" "$DATA/clickhouse/tmp" "$DATA/clickhouse/logs" \
        "$DATA/clickhouse/user_files" "$DATA/clickhouse/format_schemas" "$DATA/clickhouse/access" \
        "$DATA/postgres" "$DATA/app-data/state/runs" "$DATA/app-data/state/chats" \
        "$DATA/app-data/state/portfolios" "$DATA/app-data/results" \
        "$DATA/logs" "$DATA/run" "$ETC" "$ETC/clickhouse" "$ETC/postgres"
    chmod 700 "$DATA" "$ETC" "$DATA/run" "$DATA/postgres"
    if [ ! -d "$BIN" ]; then
        mkdir -p "$BIN"
        chmod 755 "$BIN"
    fi
}

install_launcher() {
    chmod +x "$PREFIX/bin/tinvest"
    ln -sfn "$PREFIX/bin/tinvest" "$BIN/tinvest" || die "Cannot create $BIN/tinvest"
    case ":${PATH}:" in
        *":$BIN:"*) ;;
        *)
            log "Note: $BIN is not in PATH. Add it, for example:"
            log "  export PATH=\"$BIN:\$PATH\"   # add to ~/.profile or ~/.bashrc"
            ;;
    esac
}

verify_launcher() {
    "$BIN/tinvest" version >/dev/null 2>&1 || die "The launcher at $BIN/tinvest does not work"
}

# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------

dry_run() {
    local stage
    stage=$(mktemp -d "${TMPDIR:-/tmp}/tinvest-dry-run.XXXXXX") || die "Cannot create a temporary directory"
    log "Dry run: rendering the configuration into $stage"
    render_configs "$stage/etc" "$stage/prefix"
    log "Rendered files:"
    log "  $stage/etc/config.env                      (0600)"
    log "  $stage/etc/clickhouse/config.xml"
    log "  $stage/etc/clickhouse/users.xml"
    log "  $stage/etc/postgres/postgresql.conf"
    log "  $stage/etc/postgres/pg_hba.conf"
    log "  $stage/etc/ca-bundle.crt"
    log "  $stage/prefix/share/paths.conf"
    log "Dry run OK. Nothing was installed."
    log "  PREFIX=$PREFIX"
    log "  DATA=$DATA"
    log "  ETC=$ETC"
    log "  BIN=$BIN"
    log "  ports: api=$API_PORT pg=$PG_PORT clickhouse=http:$CH_HTTP_PORT native:$CH_TCP_PORT"
    if [ "$PG_ENABLED" = "1" ]; then
        log "  run store: postgres"
    else
        log "  run store: file (--no-postgres)"
    fi
    log "  seed: $([ "$SEED" = "1" ] && printf 'yes' || printf 'no (--no-seed)')"
}

summary() {
    local version
    version=$(archive_version)
    log ""
    log "tinvest ${version:-unknown} installed successfully."
    log ""
    log "  code:    $PREFIX"
    log "  data:    $DATA"
    log "  config:  $ETC"
    log "  binary:  $BIN/tinvest"
    log ""
    log "  API:            http://127.0.0.1:$API_PORT"
    if [ "$PG_ENABLED" = "1" ]; then
        log "  PostgreSQL:     127.0.0.1:$PG_PORT (socket: $DATA/run)"
    else
        log "  PostgreSQL:     disabled (--no-postgres, file-backed run history)"
    fi
    log "  ClickHouse:     127.0.0.1:$CH_HTTP_PORT (http), $CH_TCP_PORT (native)"
    log ""
    log "Start the terminal UI:  tinvest"
    log "Start the HTTP API:     tinvest api"
    log "Check the install:      tinvest doctor"
    log "Demo without data:      tinvest --demo"
    log ""
    log "No API token is set; demo mode works without one. To add a token:"
    log "  tinvest token set <TOKEN>"
    log ""
}

rollback_on_error() {
    local code=$?
    [ "$code" -eq 0 ] && return 0
    trap - EXIT
    warn "Installation failed (exit $code); rolling back $PREFIX"
    if [ "${SWAPPED:-0}" = "1" ]; then
        stop_services >/dev/null 2>&1 || true
        rm -rf "$PREFIX"
        if [ -d "$PREFIX.old" ]; then
            mv "$PREFIX.old" "$PREFIX"
        fi
    fi
    if [ -n "${STAGE:-}" ] && [ -d "$STAGE" ]; then
        rm -rf "$STAGE"
    fi
    warn "Data in $DATA and configuration in $ETC were left untouched."
    [ -n "$INSTALL_LOG" ] && warn "See $INSTALL_LOG for details."
    exit "$code"
}

real_install() {
    mkdir -p "$DATA/logs"
    chmod 700 "$DATA" "$DATA/logs"
    INSTALL_LOG="$DATA/logs/install.log"
    : >"$INSTALL_LOG"
    chmod 600 "$INSTALL_LOG"
    export INSTALL_LOG

    trap rollback_on_error EXIT

    log "Installing tinvest"
    log "  from:   $SRC_DIR"
    log "  prefix: $PREFIX"
    log "  data:   $DATA"
    log "  etc:    $ETC"
    log "  log:    $INSTALL_LOG"

    create_dirs
    build_stage
    swap_prefix
    render_configs "$ETC" "$PREFIX"
    link_app_paths
    load_rendered_config
    export_app_env

    prepare_venv

    if [ "$PG_ENABLED" = "1" ]; then
        init_pg
        start_pg
        ensure_pg_database
    fi
    start_ch
    ensure_schema_ch

    if [ "$SEED" = "1" ]; then
        seed_import
    else
        log "Seed import skipped (--no-seed)"
    fi

    log "Stopping services (they start on demand with 'tinvest')..."
    stop_services

    if [ -d "$PREFIX.old" ]; then
        rm -rf "$PREFIX.old"
    fi
    if [ "$DROP_WHEELS" = "1" ]; then
        log "Removing vendor/wheels (--drop-wheels)..."
        rm -rf "$PREFIX/vendor/wheels"
    fi

    install_launcher
    verify_launcher

    trap - EXIT
    summary
}

main() {
    parse_args "$@"
    validate_layout
    validate_ports

    PG_BIN="$PREFIX/vendor/postgres/bin"
    PGDATA="$DATA/postgres/data"
    VENV_PY="$PREFIX/app/.venv/bin/python"
    RUNTIME_PY="$PREFIX/runtime/bin/python3.12"
    CH_HOST=127.0.0.1

    preflight
    init_secrets
    check_ports

    if [ "$DRY_RUN" = "1" ]; then
        dry_run
        return 0
    fi
    real_install
}

main "$@"
