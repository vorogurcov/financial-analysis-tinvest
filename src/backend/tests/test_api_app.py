"""API wiring: dependency injection and the recovery error policy."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import Run, utc_now
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore


def make_service(store, tmp_path) -> RunService:
    return RunService(
        store,
        lambda **kwargs: {},
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )


def make_run(run_id: str = "abc") -> Run:
    now = utc_now()
    return Run(
        id=run_id,
        experiment="distribution",
        status="done",
        created_at=now,
        updated_at=now + timedelta(seconds=1),
    )


def test_create_app_uses_the_injected_service(tmp_path) -> None:
    from tinvest.api.app import create_app

    store = FileRunStore(tmp_path / "runs")
    store.save(make_run())
    client = TestClient(create_app(make_service(store, tmp_path)))

    response = client.get("/api/runs")

    assert response.status_code == 200
    payload = response.json()
    assert [run["id"] for run in payload["runs"]] == ["abc"]
    assert payload["total"] == 1


def test_file_store_recovery_failure_does_not_block_startup(tmp_path) -> None:
    from tinvest.api.app import create_app

    class BrokenFileStore(FileRunStore):
        kind = "file"

        def list(self, **kwargs):
            raise RuntimeError("state directory is gone")

    client = TestClient(create_app(make_service(BrokenFileStore(tmp_path), tmp_path)))
    assert client.get("/api/health").json() == {"status": "ok"}


def test_postgres_recovery_failure_is_fatal(tmp_path) -> None:
    from tinvest.api.app import create_app

    class BrokenPostgresStore:
        kind = "postgres"

        def save(self, run):  # pragma: no cover - never reached
            raise AssertionError

        def get(self, run_id):  # pragma: no cover - never reached
            return None

        def list(self, **kwargs):
            raise RuntimeError("database is unreachable")

    with pytest.raises(RuntimeError, match="unreachable"):
        create_app(make_service(BrokenPostgresStore(), tmp_path))


# ----------------------------------------------------------------------
# /api/tickers: the catalog lives in ClickHouse


def _client(tmp_path):
    from tinvest.api.app import create_app

    return TestClient(create_app(make_service(FileRunStore(tmp_path / "runs"), tmp_path)))


def test_tickers_without_clickhouse_is_503_not_empty(tmp_path) -> None:
    # The autouse fixture hides TINVEST_CLICKHOUSE_HOST: a live catalog cannot
    # be read, and an empty list would disguise that as "no instruments".
    response = _client(tmp_path).get("/api/tickers")

    assert response.status_code == 503
    assert "Каталог бумаг недоступен" in response.json()["detail"]


def test_tickers_unreachable_clickhouse_is_503(tmp_path, monkeypatch) -> None:
    from tinvest.api import app as app_module
    from tinvest.clickhouse.errors import ClickHouseUnavailable

    def boom():
        raise ClickHouseUnavailable("ClickHouse is unreachable at http://localhost:8123")

    monkeypatch.setattr(app_module, "included_tickers", boom)

    response = _client(tmp_path).get("/api/tickers")

    assert response.status_code == 503
    assert "unreachable" in response.json()["detail"]


def test_tickers_returns_the_catalog(tmp_path, monkeypatch) -> None:
    from tinvest.api import app as app_module

    monkeypatch.setattr(
        app_module,
        "included_tickers",
        lambda: [{"ticker": "SBER", "name": "Сбербанк", "sector": "banks"}],
    )

    response = _client(tmp_path).get("/api/tickers")

    assert response.status_code == 200
    assert response.json()[0]["ticker"] == "SBER"


def test_tickers_empty_catalog_is_an_empty_list(tmp_path, monkeypatch) -> None:
    from tinvest.api import app as app_module

    monkeypatch.setattr(app_module, "included_tickers", lambda: [])

    response = _client(tmp_path).get("/api/tickers")

    assert response.status_code == 200
    assert response.json() == []
