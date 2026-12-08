"""Store selection rules: TINVEST_RUN_STORE x DSN."""

from __future__ import annotations

import pytest

from tinvest.runs.store import FileRunStore
from tinvest.runs.store_factory import build_run_store, resolve_store_kind
from tinvest.runs.store_postgres import PostgresRunStore

DSN = "postgresql://tinvest:secret@localhost:5432/tinvest"


def test_file_kind_ignores_dsn(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "file")
    store = build_run_store(dsn=DSN)
    assert isinstance(store, FileRunStore)
    assert store.kind == "file"


def test_postgres_kind_requires_dsn(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "postgres")
    with pytest.raises(RuntimeError, match="TINVEST_DATABASE_URL"):
        build_run_store()


def test_postgres_kind_with_dsn_does_not_connect(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "postgres")
    store = build_run_store(dsn=DSN)
    try:
        assert isinstance(store, PostgresRunStore)
        assert store.kind == "postgres"
        # Construction is lazy: no server exists at this host and nothing hung.
        assert "secret" not in repr(store)
    finally:
        store.close()


def test_auto_prefers_postgres_when_dsn_is_set(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "auto")
    monkeypatch.setenv("TINVEST_DATABASE_URL", DSN)
    store = build_run_store()
    try:
        assert isinstance(store, PostgresRunStore)
    finally:
        store.close()


def test_auto_falls_back_to_files_without_dsn(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "auto")
    store = build_run_store()
    assert isinstance(store, FileRunStore)


def test_auto_is_the_default(monkeypatch) -> None:
    monkeypatch.delenv("TINVEST_RUN_STORE", raising=False)
    assert isinstance(build_run_store(), FileRunStore)


def test_db_dsn_is_a_fallback(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "auto")
    monkeypatch.setenv("TINVEST_DB_DSN", DSN)
    store = build_run_store()
    try:
        assert isinstance(store, PostgresRunStore)
    finally:
        store.close()


def test_explicit_arguments_beat_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "postgres")
    monkeypatch.setenv("TINVEST_DATABASE_URL", DSN)
    assert isinstance(build_run_store(kind="file"), FileRunStore)


def test_unknown_kind_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "redis")
    with pytest.raises(ValueError, match="redis"):
        build_run_store()


def test_resolve_store_kind_reports_the_choice(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "auto")
    assert resolve_store_kind() == "file"
    assert resolve_store_kind(dsn=DSN) == "postgres"
    assert resolve_store_kind(kind="file", dsn=DSN) == "file"


def test_postgres_store_rejects_an_empty_dsn(monkeypatch) -> None:
    monkeypatch.delenv("TINVEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("TINVEST_DB_DSN", raising=False)
    with pytest.raises(RuntimeError, match="DSN"):
        PostgresRunStore()
