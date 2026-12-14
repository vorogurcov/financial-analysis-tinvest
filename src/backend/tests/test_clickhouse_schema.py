"""DDL invariants that must survive any future edit of ``schema.py``."""

from __future__ import annotations

from tinvest.clickhouse.schema import CH_MIGRATIONS, MIGRATIONS_TABLE


def _statements(version: str) -> tuple[str, ...]:
    for name, statements in CH_MIGRATIONS:
        if name == version:
            return statements
    raise AssertionError(f"missing migration {version}")


def test_migrations_table_is_not_a_migration() -> None:
    assert "ch_schema_migrations" in MIGRATIONS_TABLE
    assert all(
        "ch_schema_migrations" not in statement
        for _, statements in CH_MIGRATIONS
        for statement in statements
    )


def test_versions_are_unique_and_append_only() -> None:
    versions = [version for version, _ in CH_MIGRATIONS]
    assert versions == sorted(versions)
    assert len(versions) == len(set(versions))
    assert versions[0] == "0001_initial"


def test_publications_registry_uses_replacing_merge_tree() -> None:
    ddl = _statements("0001_initial")[0]
    assert "ReplacingMergeTree(published_at)" in ddl
    assert "ORDER BY sample_id" in ddl
    assert "content_schema" in ddl


def test_panel_ddl_contract() -> None:
    ddl = _statements("0001_initial")[1]

    assert "ReplacingMergeTree(inserted_at)" in ddl
    assert "ORDER BY (sample_id, ticker, time)" in ddl
    assert "PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))" in ddl
    assert "sample_id          String" in ddl
    assert "LowCardinality(String)" in ddl
    nullable_lines = [line for line in ddl.splitlines() if "Nullable" in line]
    assert len(nullable_lines) == 1
    assert "log_return" in nullable_lines[0]
    assert "Nullable(Float64)" in nullable_lines[0]


def test_market_ddl_contract() -> None:
    ddl = _statements("0001_initial")[2]

    assert "ReplacingMergeTree(inserted_at)" in ddl
    assert "ORDER BY (sample_id, time)" in ddl
    assert "PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))" in ddl
    assert "Nullable" not in ddl


def test_panel_order_by_starts_with_sample_id() -> None:
    ddl = _statements("0001_initial")[1]
    line = next(line for line in ddl.splitlines() if line.startswith("ORDER BY"))
    assert line.strip().startswith("ORDER BY (sample_id")


# ----------------------------------------------------------------------
# 0002_market_source: layer 1


def test_market_source_is_a_separate_append_only_version() -> None:
    versions = [version for version, _ in CH_MIGRATIONS]
    assert versions == ["0001_initial", "0002_market_source"]
    assert len(_statements("0002_market_source")) == 5


def test_candles_daily_key_contains_the_board_and_figi_is_provenance() -> None:
    ddl = _statements("0002_market_source")[0]

    assert "CREATE TABLE IF NOT EXISTS candles_daily" in ddl
    assert "ReplacingMergeTree(fetched_at)" in ddl
    # D11: class_code is part of the key, so the same ticker on another board
    # never mixes with TQBR history.
    assert "ORDER BY (ticker, class_code, time)" in ddl
    order_by = next(line for line in ddl.splitlines() if line.startswith("ORDER BY"))
    assert "figi" not in order_by
    assert "PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))" in ddl
    assert "Nullable" not in ddl
    assert "source" in ddl and "DEFAULT 'api'" in ddl
    assert "fetched_at" in ddl and "DEFAULT now64(3)" in ddl


def test_universe_catalog_is_a_snapshot_per_catalog_id() -> None:
    ddl = _statements("0002_market_source")[1]

    assert "ReplacingMergeTree(inserted_at)" in ddl
    assert "ORDER BY (catalog_id, ticker)" in ddl
    assert "Boolean" not in ddl
    for column in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        line = next(
            line for line in ddl.splitlines() if line.strip().startswith(column)
        )
        assert line.split()[-1].rstrip(",") == "Bool", line


def test_universe_builds_is_the_commit_marker() -> None:
    ddl = _statements("0002_market_source")[2]

    assert "ReplacingMergeTree(built_at)" in ddl
    assert "ORDER BY catalog_id" in ddl
    assert "Array(String)" in ddl
    assert "content_schema" in ddl


def test_fetch_errors_is_an_append_only_journal() -> None:
    ddl = _statements("0002_market_source")[3]

    # D8: history of failures is valuable; nothing is deleted or collapsed.
    assert "ENGINE = MergeTree" in ddl
    assert "ReplacingMergeTree" not in ddl
    assert "ORDER BY (catalog_id, ticker, occurred_at)" in ddl


def test_dropped_returns_is_keyed_by_sample() -> None:
    ddl = _statements("0002_market_source")[4]

    assert "ReplacingMergeTree(inserted_at)" in ddl
    assert "ORDER BY (sample_id, ticker, time)" in ddl
    assert "Nullable" not in ddl


def test_layer_one_has_no_nullable_columns() -> None:
    for ddl in _statements("0002_market_source"):
        assert "Nullable" not in ddl
