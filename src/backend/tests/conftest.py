"""Shared test configuration.

The suite must never depend on a PostgreSQL server and must never wander into
a developer's real database by accident. The autouse fixture forces the file
store and hides every DSN variable; PostgreSQL tests read their own dedicated
``TINVEST_TEST_DATABASE_URL`` and skip when it is absent.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_run_store_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "file")
    monkeypatch.delenv("TINVEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("TINVEST_DB_DSN", raising=False)
    monkeypatch.delenv("TINVEST_OWNER_HOST", raising=False)
    # Never let a developer's local .env turn the suite into a database test.
    for module in ("tinvest.db.config", "tinvest.runs.store", "tinvest.tui.cli"):
        monkeypatch.setattr(f"{module}.load_dotenv", lambda *args, **kwargs: None)
    yield
