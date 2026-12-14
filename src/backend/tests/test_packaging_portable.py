"""Contract tests for the portable distribution scaffolding.

The distribution itself is built in GitHub Actions; these tests only pin the
parts that a developer can break in the repository: the shell scripts must
parse, the committed seed must match the current ClickHouse schema and its own
hashes, and ``make_seed.py`` must stay importable without the application's
dependencies.

The end-to-end install (no root, no network, glibc 2.28) is covered by
``packaging/portable/tests/*.bats`` and by the container smoke job in
``.github/workflows/release-linux.yml``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PKG_DIR = REPO_ROOT / "packaging" / "portable"
SEED_DIR = PKG_DIR / "share" / "seed"

SHELL_SCRIPTS = (
    PKG_DIR / "install.sh",
    PKG_DIR / "uninstall.sh",
    PKG_DIR / "bin" / "tinvest",
    PKG_DIR / "lib" / "common.sh",
    PKG_DIR / "lib" / "seed.sh",
    PKG_DIR / "tests" / "smoke-container.sh",
)


def _load_make_seed():
    path = PKG_DIR / "make_seed.py"
    spec = importlib.util.spec_from_file_location("make_seed", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("script", SHELL_SCRIPTS, ids=lambda path: path.name)
def test_shell_script_parses(script: Path) -> None:
    assert script.is_file(), script
    subprocess.run(["bash", "-n", str(script)], check=True)


def test_launcher_and_installer_are_executable() -> None:
    for script in (PKG_DIR / "install.sh", PKG_DIR / "uninstall.sh", PKG_DIR / "bin" / "tinvest"):
        assert script.stat().st_mode & 0o111, f"{script} is not executable"


def test_seed_manifest_matches_current_schema_and_files() -> None:
    from tinvest.clickhouse.schema import CH_MIGRATIONS

    manifest = json.loads((SEED_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["doc"] == "seed"
    assert manifest["ch_schema_version"] == CH_MIGRATIONS[-1][0]
    assert len(manifest["tickers"]) == 15
    assert manifest["sample_id"]
    assert manifest["catalog_id"]

    assert {f"{table}.native.gz" for table in manifest["rows"]} == set(manifest["sha256"])
    for table, rows in manifest["rows"].items():
        assert rows >= 0
        path = SEED_DIR / "clickhouse" / f"{table}.native.gz"
        assert path.is_file(), path
        name = path.name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest["sha256"][name]


def test_make_seed_covers_every_table_from_the_plan() -> None:
    make_seed = _load_make_seed()
    tables = {table for table, _ in make_seed.TABLES}
    assert tables == {
        "candles_daily",
        "universe_catalog",
        "universe_builds",
        "fetch_errors",
        "dropped_returns",
        "panel_daily",
        "market_daily",
        "sample_publications",
        "ch_schema_migrations",
    }
    # Append-only MergeTree journals reject FINAL; everything else must use it.
    predicates = dict(make_seed.TABLES)
    assert "FINAL" not in predicates["fetch_errors"]
    for table, predicate in predicates.items():
        if table != "fetch_errors":
            assert "FINAL" in predicate, table


def test_make_seed_quotes_values_safely() -> None:
    make_seed = _load_make_seed()
    assert make_seed.sql_quote("SBER") == "'SBER'"
    assert make_seed.sql_quote("it's") == "'it\\'s'"
    assert make_seed.sql_quote("a\\b") == "'a\\\\b'"


def test_make_seed_default_output_is_inside_the_package() -> None:
    make_seed = _load_make_seed()
    args = make_seed.parse_args([])
    assert args.out == SEED_DIR


def test_templates_use_only_known_placeholders() -> None:
    known = {
        "TOKEN",
        "API_PORT",
        "RUN_STORE",
        "DATABASE_URL",
        "DATA",
        "CH_HTTP_PORT",
        "CH_TCP_PORT",
        "CH_DB",
        "CH_USER",
        "CH_PASSWORD",
        "CH_PASSWORD_SHA256",
        "ETC",
        "PREFIX",
        "BIN",
        "PG_ENABLED",
        "PG_PORT",
    }
    for template in (PKG_DIR / "share" / "templates").glob("*.in"):
        used = set(re.findall(r"@@([A-Z0-9_]+)@@", template.read_text(encoding="utf-8")))
        assert used <= known, f"{template.name} uses {used - known}"
