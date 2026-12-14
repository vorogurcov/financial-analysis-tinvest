"""End-to-end run lifecycle on PostgreSQL (integration, opt-in).

Run with::

    TINVEST_TEST_DATABASE_URL=postgresql://tinvest:tinvest@localhost:5432/tinvest_test \\
    uv run pytest -m postgres
"""

from __future__ import annotations

import os
import socket
import threading
import time

import pytest

from tinvest.db.config import normalize_dsn
from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import ACTIVE_STATUSES, Run, TERMINAL_STATUSES, utc_now
from tinvest.runs.service import RunService
from tinvest.runs import service as service_module
from tinvest.runs.store_postgres import PostgresRunStore

pytestmark = pytest.mark.postgres

TEST_DSN_ENV = "TINVEST_TEST_DATABASE_URL"


def _test_dsn() -> str:
    dsn = os.getenv(TEST_DSN_ENV, "").strip()
    if not dsn:
        pytest.skip(f"set {TEST_DSN_ENV} to run PostgreSQL tests")
    return normalize_dsn(dsn)


def _truncate(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn) as connection:
        connection.execute("DELETE FROM runs")


def _store(*, clean: bool = True) -> PostgresRunStore:
    store = PostgresRunStore(dsn=_test_dsn())
    store.list(limit=0)  # apply migrations
    if clean:
        _truncate(_test_dsn())
    return store


def _wait_terminal(service: RunService, run_id: str, timeout: float = 5.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} did not finish")


@pytest.fixture
def store():
    postgres = _store()
    try:
        yield postgres
    finally:
        _truncate(_test_dsn())
        postgres.close()


def test_service_persists_phases_and_result(store) -> None:
    def runner(**kwargs):
        kwargs["on_phase"]("preparing_sample")
        kwargs["on_phase"]("running")
        return {
            "summary": {"mean": 0.4},
            "charts": [{"id": "regimes", "kind": "bar"}],
            "message": "ok",
            "sample_meta": {"fingerprint": "sha256:abc"},
        }

    service = RunService(
        store,
        runner,
        root=".",
        git_reader=lambda root: GitInfo("main", "deadbeef", False),
    )
    run = service.start(
        experiment="distribution",
        token="token",
        params={"window": 63},
        sample={"lookback_days": 30},
    )
    finished = _wait_terminal(service, run.id)

    assert finished.status == "done"
    assert finished.summary == {"mean": 0.4}
    assert finished.charts == [{"id": "regimes", "kind": "bar"}]
    assert finished.message == "ok"
    assert finished.sample_fingerprint == "sha256:abc"
    assert finished.started_at is not None
    assert finished.finished_at is not None

    reader = _store(clean=False)
    try:
        reloaded = reader.get(run.id)
    finally:
        reader.close()
    assert reloaded is not None
    assert reloaded.status == "done"
    assert reloaded.params == {"window": 63}
    assert reloaded.sample == {"lookback_days": 30}
    assert reloaded.git_branch == "main"


def test_service_persists_before_execution_and_blocks_second_run(store) -> None:
    started = threading.Event()
    release = threading.Event()

    def blocking_runner(**kwargs):
        started.set()
        release.wait(timeout=5.0)
        return {"summary": {}, "charts": [], "message": None}

    service = RunService(
        store,
        blocking_runner,
        root=".",
        git_reader=lambda root: GitInfo(),
    )
    try:
        first = service.start(
            experiment="distribution",
            token="token",
            params={},
            sample={"lookback_days": 30},
        )
        assert started.wait(timeout=3.0)

        # A different connection sees the row while the runner is still busy.
        reader = _store(clean=False)
        try:
            persisted = reader.get(first.id)
        finally:
            reader.close()
        assert persisted is not None
        assert persisted.status in ACTIVE_STATUSES

        with pytest.raises(RuntimeError, match=first.id):
            service.start(
                experiment="volume",
                token="token",
                params={},
                sample={"lookback_days": 30},
            )
    finally:
        release.set()

    finished = _wait_terminal(service, first.id)
    assert finished.status == "done"


def test_recover_closes_foreign_dead_owner(store, monkeypatch) -> None:
    now = utc_now()
    store.save(
        Run(
            id="stale",
            experiment="distribution",
            status="running",
            created_at=now,
            updated_at=now,
            owner_host=socket.gethostname(),
            owner_pid=4321,
        )
    )
    monkeypatch.setattr(service_module, "_pid_alive", lambda pid: False)

    service = RunService(
        store,
        lambda **kwargs: {},
        root=".",
        git_reader=lambda root: GitInfo(),
    )
    assert service.recover() == 1

    reader = _store(clean=False)
    try:
        reloaded = reader.get("stale")
    finally:
        reader.close()
    assert reloaded is not None
    assert reloaded.status == "error"
    assert "interrupted" in (reloaded.error or "")
    assert reloaded.finished_at is not None


def test_recover_skips_a_live_owner(store, monkeypatch) -> None:
    now = utc_now()
    store.save(
        Run(
            id="live",
            experiment="distribution",
            status="running",
            created_at=now,
            updated_at=now,
            owner_host=socket.gethostname(),
            owner_pid=4321,
        )
    )
    monkeypatch.setattr(service_module, "_pid_alive", lambda pid: True)

    service = RunService(
        store,
        lambda **kwargs: {},
        root=".",
        git_reader=lambda root: GitInfo(),
    )
    assert service.recover() == 0
    reader = _store(clean=False)
    try:
        assert reader.get("live").status == "running"
    finally:
        reader.close()
