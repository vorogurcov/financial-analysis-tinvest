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
