#!/usr/bin/env bash
#
# Remove a portable tinvest installation.
#
# By default only the code ($PREFIX) and the launcher ($BIN/tinvest) are
# removed. Data ($DATA) and configuration/secrets ($ETC) stay, so a later
# reinstall keeps the token, the databases and the run history. ``--purge``
# removes those too and asks for confirmation unless ``--yes`` is given.
#
# Nothing outside the user's home is touched; there is no systemd unit, no
# package manager entry and no system user.

set -Eeuo pipefail
unset CDPATH

SRC_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

# shellcheck source=lib/common.sh
. "$SRC_DIR/lib/common.sh"

APP_ID=tinvest
PREFIX="${HOME}/.local/opt/${APP_ID}"
DATA="${XDG_DATA_HOME:-${HOME}/.local/share}/${APP_ID}"
ETC="${XDG_CONFIG_HOME:-${HOME}/.config}/${APP_ID}"
BIN="${HOME}/.local/bin"

PURGE=0
ASSUME_YES=0
FORCE=0
DATA_SET=0
ETC_SET=0
BIN_SET=0

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [options]

Directories (must match the ones used at install time; the launcher's
share/paths.conf is read automatically when the prefix still exists):
  --prefix DIR   code, runtime and vendor   (~/.local/opt/tinvest)
  --data-dir DIR mutable data               (~/.local/share/tinvest)
  --etc-dir DIR  configuration and secrets  (~/.config/tinvest)
  --bin-dir DIR  launcher symlink           (~/.local/bin)

Options:
  --purge        also delete data and configuration (irreversible)
  --yes          do not ask for confirmation with --purge
  --force        remove a prefix that has no .installed marker
  -h, --help     this text

Without --purge, data and configuration are kept: reinstalling keeps the
token, passwords, databases and run history.
EOF
}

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
                DATA_SET=1
                shift 2
                ;;
            --data-dir=*) DATA=${1#*=}; DATA_SET=1; shift ;;
            --etc-dir)
                need_value "$@"
                ETC=$2
                ETC_SET=1
                shift 2
                ;;
            --etc-dir=*) ETC=${1#*=}; ETC_SET=1; shift ;;
            --bin-dir)
                need_value "$@"
                BIN=$2
                BIN_SET=1
                shift 2
                ;;
            --bin-dir=*) BIN=${1#*=}; BIN_SET=1; shift ;;
            --purge) PURGE=1; shift ;;
            --yes) ASSUME_YES=1; shift ;;
            --force) FORCE=1; shift ;;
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

normalize_path() {
    local value=$1 tilde='~'
    if [ "$value" = "$tilde" ]; then
        value=$HOME
    elif [ "${value:0:2}" = "${tilde}/" ]; then
        value="${HOME}/${value:2}"
    fi
    case $value in
        /*) ;;
        *) die "Path must be absolute: $value" ;;
    esac
    while [ "${value%/}" != "$value" ] && [ "$value" != "/" ]; do
        value=${value%/}
    done
    printf '%s\n' "$value"
}

#: Read the directory layout of the installation being removed. Explicit
#: flags win; paths.conf fills the rest.
adopt_installed_layout() {
    local paths="$PREFIX/share/paths.conf" value
    PREFIX=$(normalize_path "$PREFIX")
    if [ -f "$paths" ]; then
        if [ "$DATA_SET" != "1" ]; then
            value=$(env_value "$paths" DATA || true)
            [ -n "$value" ] && DATA=$value
        fi
        if [ "$ETC_SET" != "1" ]; then
            value=$(env_value "$paths" ETC || true)
            [ -n "$value" ] && ETC=$value
        fi
        if [ "$BIN_SET" != "1" ]; then
            value=$(env_value "$paths" BIN || true)
            [ -n "$value" ] && BIN=$value
        fi
    fi
    DATA=$(normalize_path "$DATA")
    ETC=$(normalize_path "$ETC")
    BIN=$(normalize_path "$BIN")
}

#: rm -rf with a guard against the obvious catastrophes.
safe_remove_tree() {
    local target=$1
    case $target in
        '' | '/' | "$HOME" | "$HOME/." | "$HOME/.local" | "$HOME/.local/share")
            die "Refusing to remove $target"
            ;;
    esac
    if [ ! -e "$target" ]; then
        return 0
    fi
    if [ ! -d "$target" ]; then
        die "Not a directory: $target"
    fi
    rm -rf "$target"
}

confirm_purge() {
    local answer
    if [ "$ASSUME_YES" = "1" ]; then
        return 0
    fi
    if [ ! -t 0 ]; then
        die "--purge deletes data and configuration; pass --yes in a non-interactive session"
    fi
    printf 'This deletes the databases, run history and secrets in:\n  %s\n  %s\n' "$DATA" "$ETC" >&2
    printf "Type 'yes' to continue: " >&2
    read -r answer
    [ "$answer" = "yes" ] || die "Aborted"
}

main() {
    parse_args "$@"
    adopt_installed_layout

    if [ -e "$PREFIX" ] && [ ! -f "$PREFIX/.installed" ] && [ "$FORCE" != "1" ]; then
        die "$PREFIX does not look like a tinvest installation; use --force to remove it anyway"
    fi

    if [ -x "$PREFIX/bin/tinvest" ] && [ -f "$PREFIX/share/paths.conf" ]; then
        log "Stopping services..."
        "$PREFIX/bin/tinvest" stop || warn "Could not stop the services cleanly"
    fi

    if [ -L "$BIN/tinvest" ]; then
        local target
        target=$(readlink "$BIN/tinvest" || true)
        case $target in
            "$PREFIX/bin/tinvest") rm -f "$BIN/tinvest" ;;
            *)
                if [ "$FORCE" = "1" ]; then
                    rm -f "$BIN/tinvest"
                else
                    warn "$BIN/tinvest points to $target, not to this installation; leaving it"
                fi
                ;;
        esac
    elif [ -e "$BIN/tinvest" ] && [ "$FORCE" = "1" ]; then
        rm -f "$BIN/tinvest"
    fi

    if [ -e "$PREFIX" ]; then
        log "Removing $PREFIX..."
        safe_remove_tree "$PREFIX"
    fi

    if [ "$PURGE" = "1" ]; then
        confirm_purge
        log "Removing $DATA..."
        safe_remove_tree "$DATA"
        log "Removing $ETC..."
        safe_remove_tree "$ETC"
        log "Purged everything."
    else
        log "Removed the application. Kept:"
        log "  data:   $DATA"
        log "  config: $ETC"
        log "Re-run install.sh to use them again, or ./uninstall.sh --purge --yes to delete them."
    fi
}

main "$@"
