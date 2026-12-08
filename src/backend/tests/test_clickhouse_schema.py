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
