#!/usr/bin/env bats
#
# The launcher and the uninstaller on an installed tree that has no services
# and no runtime: commands that must work without either.

load helpers

setup() {
    new_workdir
    make_fake_archive
    make_installed_tree
}

teardown() {
    remove_fake_archive
}

@test "tinvest version reads dist-info/manifest.json" {
    run "$BIN/tinvest" version
    [ "$status" -eq 0 ]
    [ "$output" = "tinvest 0.1.0" ]
}

@test "tinvest --help exits 0 and lists the commands" {
    run "$BIN/tinvest" --help
    [ "$status" -eq 0 ]
    [[ "$output" == *"tinvest api"* ]]
    [[ "$output" == *"tinvest doctor"* ]]
    [[ "$output" == *"tinvest reseed"* ]]
}

@test "an unknown command prints help and exits 2" {
    run "$BIN/tinvest" frobnicate
    [ "$status" -eq 2 ]
    [[ "$output" == *"Usage: tinvest"* ]]
}

@test "tinvest status works when every service is stopped" {
    run "$BIN/tinvest" status
    [ "$status" -eq 0 ]
    [[ "$output" == *"postgresql:  disabled"* ]]
    [[ "$output" == *"clickhouse:  stopped"* ]]
    [[ "$output" == *"api:         not running"* ]]
}

@test "token set rewrites TINVEST_TOKEN atomically and keeps mode 0600" {
    run "$BIN/tinvest" token set t.abcdef_0123456789
    [ "$status" -eq 0 ]
    grep -q '^TINVEST_TOKEN=t.abcdef_0123456789$' "$ETC/config.env"
    [ "$(stat -c '%a' "$ETC/config.env")" = "600" ]
    [[ "$output" != *"t.abcdef_0123456789"* ]]
}

@test "token set rejects characters that would break config.env" {
    run "$BIN/tinvest" token set 'bad token with spaces'
    [ "$status" -ne 0 ]
    grep -q '^TINVEST_TOKEN=$' "$ETC/config.env"
}

@test "uninstall keeps data and config by default" {
    run "$ARCHIVE/uninstall.sh" --prefix "$PREFIX"
    [ "$status" -eq 0 ]
    [ ! -e "$PREFIX" ]
    [ ! -e "$BIN/tinvest" ]
    [ -d "$DATA" ]
    [ -d "$ETC" ]
}

@test "uninstall --purge --yes removes data and config" {
    run "$ARCHIVE/uninstall.sh" --prefix "$PREFIX" --purge --yes
    [ "$status" -eq 0 ]
    [ ! -e "$PREFIX" ]
    [ ! -e "$DATA" ]
    [ ! -e "$ETC" ]
}
