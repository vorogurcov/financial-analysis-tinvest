"""Queued runs: enqueue/advance, cancellation, recovery and API acceptance."""

from __future__ import annotations

import threading
import time

from fastapi.testclient import TestClient

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import CANCELED, DONE, ERROR, QUEUED, TERMINAL_STATUSES, Run, utc_now
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore


def make_service(tmp_path, runner, **kwargs) -> RunService:
    return RunService(
        FileRunStore(tmp_path / "runs"),
        runner=runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
        **kwargs,
    )


def start(service: RunService, experiment: str = "volume", *, chat_id: str | None = None) -> Run:
    return service.start(
        experiment=experiment,
        token="token",
        params={},
        sample={"lookback_days": 30},
        chat_id=chat_id,
    )


def wait_terminal(service: RunService, run_id: str, timeout: float = 3.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.005)
    raise AssertionError(f"run {run_id} did not finish")


def blocking_runner(started: threading.Event, release: threading.Event, calls: list[str] | None = None):
    def runner(**kwargs):
        if calls is not None:
            calls.append(str(kwargs.get("experiment")))
        started.set()
        release.wait(timeout=5.0)
        return {"summary": {"experiment": kwargs.get("experiment")}, "charts": [], "message": None}

    return runner


def test_enqueue_creates_queued_without_executing(tmp_path) -> None:
    calls: list[str] = []
    service = make_service(tmp_path, lambda **kwargs: calls.append("run") or {"summary": {}})

    run = service.enqueue(
        experiment="volume",
        token="token",
        params={},
        sample={},
        chat_id="chat-1",
    )

    assert run.status == QUEUED
    assert run.chat_id == "chat-1"
    assert calls == []
    assert service.active() is None
    assert [item.id for item in service.queued()] == [run.id]
    assert FileRunStore(tmp_path / "runs").get(run.id).status == QUEUED  # type: ignore[union-attr]


def test_advance_starts_oldest_and_keeps_second_queued(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    service = make_service(tmp_path, blocking_runner(started, release, calls))

    first = start(service, "volume")
    second = start(service, "correlation")

    # Only the first run was advanced by start(); the second waits in the queue.
    assert started.wait(2.0)
    active = service.active()
    assert active is not None and active.id == first.id
    assert service.get(second.id).status == QUEUED  # type: ignore[union-attr]
    assert [item.id for item in service.queued()] == [second.id]

    release.set()
    assert wait_terminal(service, first.id).status == DONE
    assert wait_terminal(service, second.id).status == DONE
    assert service.active() is None
    assert calls == ["volume", "correlation"]


def test_advance_is_a_noop_while_a_run_is_active(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    service = make_service(tmp_path, blocking_runner(started, release))

    first = start(service)
    second = service.enqueue(experiment="volume", token="token", params={}, sample={})
    assert started.wait(2.0)

    assert service.advance() is None
    assert service.active() is not None and service.active().id == first.id  # type: ignore[union-attr]
    assert service.get(second.id).status == QUEUED  # type: ignore[union-attr]

    release.set()
    wait_terminal(service, first.id)
    assert wait_terminal(service, second.id).status == DONE


def test_cancel_queued_marks_canceled_without_starting_it(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []
    service = make_service(tmp_path, blocking_runner(started, release, calls))

    first = start(service, "volume")
    assert started.wait(2.0)
    second = service.enqueue(experiment="correlation", token="token", params={}, sample={})

    assert service.cancel(second.id) is True
    canceled = service.get(second.id)
    assert canceled is not None
    assert canceled.status == CANCELED
    assert canceled.message == "Отменено до запуска"
    assert canceled.finished_at is not None
    assert service.queued() == []

    release.set()
    wait_terminal(service, first.id)
    time.sleep(0.05)
    # The canceled run never reached the runner.
    assert calls == ["volume"]
    assert service.get(second.id).status == CANCELED  # type: ignore[union-attr]
    assert service.active() is None


def test_cancel_active_run_stays_cooperative(tmp_path) -> None:
    def slow_runner(**kwargs):
        cancel = kwargs["cancel"]
        kwargs["on_phase"]("running")
        for _ in range(2000):
            time.sleep(0.002)
            cancel.check()
        return {"summary": {"unreachable": True}, "charts": [], "message": None}

    service = make_service(tmp_path, slow_runner)
    run = start(service)

    assert service.cancel(run.id) is True
    finished = wait_terminal(service, run.id)
    assert finished.status == CANCELED
    assert finished.error is None
    assert service.active() is None


def test_recover_keeps_queued_and_fails_dead_running(tmp_path) -> None:
    store = FileRunStore(tmp_path / "runs")
    now = utc_now()
    queued = Run(
        id="queued-run",
        experiment="volume",
        status=QUEUED,
        created_at=now,
        updated_at=now,
        mode="demo",
        owner_host=None,
        owner_pid=999_999,
    )
    running = Run(
        id="dead-run",
        experiment="volume",
        status="running",
        created_at=now,
        updated_at=now,
        mode="demo",
        owner_host=None,
        owner_pid=999_999,
    )
    store.save(queued)
    store.save(running)

    service = make_service(tmp_path, lambda **kwargs: {"summary": {}})
    assert service.recover() == 1

    assert store.get("queued-run").status == QUEUED  # type: ignore[union-attr]
    dead = store.get("dead-run")
    assert dead is not None
    assert dead.status == ERROR
    assert dead.finished_at is not None


def test_advance_after_recover_resumes_queue_with_token_provider(tmp_path) -> None:
    store = FileRunStore(tmp_path / "runs")
    now = utc_now()
    run = Run(
        id="restart-run",
        experiment="volume",
        status=QUEUED,
        created_at=now,
        updated_at=now,
        mode="live",
        owner_host=None,
        owner_pid=999_999,
    )
    store.save(run)
    seen: dict[str, str] = {}

    def runner(**kwargs):
        seen["token"] = kwargs["token"]
        return {"summary": {"resumed": True}, "charts": [], "message": None}

    service = make_service(tmp_path, runner, token_provider=lambda: "from-provider")
    assert service.recover() == 0
    service.advance()

    finished = wait_terminal(service, run.id)
    assert finished.status == DONE
    assert finished.summary == {"resumed": True}
    assert seen["token"] == "from-provider"


def test_advance_without_token_fails_queued_live_run_cleanly(tmp_path) -> None:
    store = FileRunStore(tmp_path / "runs")
    now = utc_now()
    run = Run(
        id="orphan-run",
        experiment="volume",
        status=QUEUED,
        created_at=now,
        updated_at=now,
        mode="live",
        owner_host=None,
        owner_pid=999_999,
    )
    store.save(run)
    service = make_service(tmp_path, lambda **kwargs: {"summary": {}}, token_provider=lambda: "")

    service.advance()

    finished = wait_terminal(service, run.id)
    assert finished.status == ERROR
    assert "TINVEST_TOKEN" in (finished.error or "")
    assert service.active() is None


def test_run_chat_id_survives_roundtrip_and_old_json() -> None:
    now = utc_now()
    run = Run(
        id="r",
        experiment="volume",
        status=QUEUED,
        created_at=now,
        updated_at=now,
        chat_id="chat-42",
    )
    payload = run.to_dict()
    assert payload["schema_version"] == 2
    assert payload["chat_id"] == "chat-42"
    assert Run.from_dict(payload).chat_id == "chat-42"

    payload.pop("chat_id")
    assert Run.from_dict(payload).chat_id is None


def test_api_accepts_second_run_as_queued_and_cancels_it(tmp_path, monkeypatch) -> None:
    from tinvest.api.app import create_app

    monkeypatch.setenv("TINVEST_TOKEN", "test-token")
    started = threading.Event()
    release = threading.Event()
    service = make_service(tmp_path, blocking_runner(started, release))
    client = TestClient(create_app(service))
    body = {
        "experiment": "distribution",
        "params": {},
        "sample": {"lookback_days": 30},
        "mode": "live",
    }

    first = client.post("/api/runs", json=body)
    assert first.status_code == 200
    assert started.wait(2.0)
    first_id = first.json()["run_id"]

    second = client.post("/api/runs", json=body)
    assert second.status_code == 200
    second_payload = second.json()
    assert second_payload["status"] == QUEUED
    second_id = second_payload["run_id"]

    canceled = client.post(f"/api/runs/{second_id}/cancel")
    assert canceled.status_code == 200
    assert client.get(f"/api/runs/{second_id}").json()["status"] == CANCELED

    release.set()
    assert wait_terminal(service, first_id).status == DONE
    assert service.get(second_id).status == CANCELED  # type: ignore[union-attr]
