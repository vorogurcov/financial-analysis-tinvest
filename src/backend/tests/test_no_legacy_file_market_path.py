"""The working path must not import the legacy file-based market layer.

This is the machine-checkable half of requirement A4/R2: the file layer stays in
the repository, stays tested, but no module of the live path may import it.
Comparison is exact on ``(source module, name)``, not a substring: a local
``read_candles_daily`` from :mod:`tinvest.clickhouse.candles` and
``included_tickers`` from :mod:`tinvest.clickhouse.catalog` are legal, while the
same names imported from ``tinvest.research.universe`` are not.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tinvest.common.paths import project_root

PACKAGE = Path(project_root()) / "tinvest"

#: ``source module -> names`` that the live path must not import.
FORBIDDEN: dict[str, frozenset[str]] = {
    "tinvest.storage": frozenset({"write_candles", "read_candles", "candles_dir"}),
    "tinvest.storage.io": frozenset({"write_candles", "read_candles", "candles_dir"}),
    "tinvest.research.panel": frozenset({"load_panel", "dropped_returns_path"}),
    "tinvest.research.universe": frozenset(
        {
            "build_universe",
            "read_universe",
            "universe_path",
            "included_tickers",
            "fetch_errors_path",
            "processed_dir",
        }
    ),
}

#: Every module of the working path, by pattern or by exact path.
SCANNED: tuple[Path, ...] = (
    *sorted((PACKAGE / "execution").glob("*.py")),
    *sorted((PACKAGE / "api").glob("*.py")),
    *sorted((PACKAGE / "market").glob("*.py")),
    PACKAGE / "analytics" / "distribution.py",
    PACKAGE / "clickhouse" / "wiring.py",
    PACKAGE / "clickhouse" / "schema.py",
    PACKAGE / "clickhouse" / "candles.py",
    PACKAGE / "clickhouse" / "catalog.py",
    PACKAGE / "clickhouse" / "journals.py",
    PACKAGE / "research" / "__main__.py",
    PACKAGE / "tui" / "cli.py",
    PACKAGE / "tui" / "app.py",
)


def imported_pairs(path: Path) -> list[tuple[str, str]]:
    """``(module, name)`` for every absolute import in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pairs: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            for alias in node.names:
                pairs.append((node.module, alias.name))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                pairs.append((alias.name, ""))
    return pairs


def violations(path: Path) -> list[str]:
    found: list[str] = []
    for module, name in imported_pairs(path):
        forbidden = FORBIDDEN.get(module)
        if forbidden and name in forbidden:
            found.append(f"{path.name}: from {module} import {name}")
    return found


def test_the_scan_covers_the_working_path() -> None:
    assert len(SCANNED) > 10
    for path in SCANNED:
        assert path.is_file(), path


def test_no_working_path_module_imports_the_file_market() -> None:
    problems = [problem for path in SCANNED for problem in violations(path)]
    assert problems == [], "\n".join(problems)


def test_a_legacy_import_is_detected(tmp_path: Path) -> None:
    module = tmp_path / "legacy_import.py"
    module.write_text("from tinvest.storage import read_candles\n", encoding="utf-8")
    assert violations(module) == ["legacy_import.py: from tinvest.storage import read_candles"]

    module.write_text(
        "from tinvest.research.universe import included_tickers\n", encoding="utf-8"
    )
    assert violations(module) == [
        "legacy_import.py: from tinvest.research.universe import included_tickers"
    ]


def test_a_same_named_import_from_the_new_layer_is_legal(tmp_path: Path) -> None:
    module = tmp_path / "new_import.py"
    module.write_text(
        "from tinvest.clickhouse.candles import read_candles_daily, write_candles_daily\n"
        "from tinvest.clickhouse.catalog import included_tickers\n"
        "from tinvest.research.universe import clean_ohlcv, moscow_today\n",
        encoding="utf-8",
    )
    assert violations(module) == []


@pytest.mark.parametrize(
    "source",
    [
        "from tinvest.storage.io import write_candles",
        "from tinvest.research.panel import load_panel",
        "from tinvest.research.universe import processed_dir",
        "from tinvest.research.universe import universe_path",
    ],
)
def test_every_documented_pair_is_forbidden(source: str, tmp_path: Path) -> None:
    module = tmp_path / "probe.py"
    module.write_text(source + "\n", encoding="utf-8")
    assert violations(module), source
