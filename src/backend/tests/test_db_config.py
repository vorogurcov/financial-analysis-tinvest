"""DSN normalization, redaction and kind parsing (no database required)."""

from __future__ import annotations

import pytest

from tinvest.db.config import database_url, normalize_dsn, redact_dsn, store_kind


def test_sqlalchemy_prefix_is_normalized() -> None:
    assert (
        normalize_dsn("postgresql+psycopg://user:pass@host:5432/db")
        == "postgresql://user:pass@host:5432/db"
    )


def test_plain_dsn_is_untouched() -> None:
    assert normalize_dsn(" postgresql://host/db ") == "postgresql://host/db"


def test_password_is_redacted() -> None:
    assert redact_dsn("postgresql://user:secret@host:5432/db") == (
        "postgresql://user:***@host:5432/db"
    )
    assert redact_dsn("postgresql://user@host/db") == "postgresql://user@host/db"


def test_database_url_prefers_the_primary_variable(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_DATABASE_URL", "postgresql+psycopg://a@primary/db")
    monkeypatch.setenv("TINVEST_DB_DSN", "postgresql://a@fallback/db")
    assert database_url() == "postgresql://a@primary/db"


def test_database_url_falls_back_to_db_dsn(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_DB_DSN", "postgresql://a@fallback/db")
    assert database_url() == "postgresql://a@fallback/db"


def test_database_url_is_none_without_configuration() -> None:
    assert database_url() is None


def test_explicit_dsn_wins(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_DATABASE_URL", "postgresql://a@env/db")
    assert database_url("postgresql://a@explicit/db") == "postgresql://a@explicit/db"


def test_store_kind_defaults_to_auto(monkeypatch) -> None:
    monkeypatch.delenv("TINVEST_RUN_STORE", raising=False)
    assert store_kind() == "auto"


def test_store_kind_rejects_unknown_values(monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "clickhouse")
    with pytest.raises(ValueError, match="clickhouse"):
        store_kind()
