"""Cancellation, run modes and terminal status contracts."""

from __future__ import annotations

import threading
import time

import pytest

from tinvest.common.cancel import CancelToken, RunCancelled
from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import CANCELED, TERMINAL_STATUSES
from tinvest.runs.models import Run, utc_now
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore


def wait_terminal(service: RunService, run_id: str, timeout: float = 3.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.005)
    raise AssertionError(f"run {run_id} did not finish")


def build_service(tmp_path, runner=None, **kwargs) -> RunService:
    return RunService(
        FileRunStore(tmp_path / "runs"),
        runner=runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
        **kwargs,
    )


def test_cancel_token_raises() -> None:
    token = CancelToken()
    token.check()
    token.cancel()
    assert token.cancelled is True
    with pytest.raises(RunCancelled):
        token.check()


def test_service_cancel_marks_canceled_without_traceback(tmp_path) -> None:
    started = threading.Event()

    def slow_runner(**kwargs):
        cancel = kwargs["cancel"]
        started.set()
        kwargs["on_phase"]("running")
        for _ in range(2000):
            time.sleep(0.002)
            cancel.check()
        return {"summary": {"unreachable": True}, "charts": [], "message": None}

    service = build_service(tmp_path, slow_runner)
    run = service.start(
        experiment="volume",
        token="token",
        params={},
        sample={"lookback_days": 30},
    )
    assert started.wait(2.0)
    assert service.cancel(run.id) is True

    finished = wait_terminal(service, run.id)
    assert finished.status == CANCELED
    assert finished.status in TERMINAL_STATUSES
    assert finished.finished_at is not None
    assert finished.error is None
    assert finished.message == "Отменено пользователем"
    assert service.active() is None
    assert service.cancel(run.id) is False


def test_cancel_unknown_run_returns_false(tmp_path) -> None:
    service = build_service(tmp_path, lambda **kwargs: {"summary": {}, "charts": []})
    assert service.cancel("missing") is False


def test_start_selects_runner_by_mode_and_persists_mode(tmp_path) -> None:
    def live_runner(**kwargs):
        return {"summary": {"source": "live"}, "charts": [], "message": None}

    def demo_runner(**kwargs):
        return {"summary": {"source": "demo"}, "charts": [], "message": None}

    service = RunService(
        FileRunStore(tmp_path / "runs"),
        runners={"live": live_runner, "demo": demo_runner},
        mode="live",
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )
    demo = service.start(
        experiment="volume",
        token="",
        params={},
        sample={},
        mode="demo",
    )
    assert demo.mode == "demo"
    finished = wait_terminal(service, demo.id)
    assert finished.summary == {"source": "demo"}
    assert FileRunStore(tmp_path / "runs").get(demo.id).mode == "demo"  # type: ignore[union-attr]

    live = service.start(
        experiment="volume",
        token="token",
        params={},
        sample={},
    )
    assert live.mode == "live"
    assert wait_terminal(service, live.id).summary == {"source": "live"}


def test_unknown_mode_is_rejected(tmp_path) -> None:
    service = build_service(tmp_path, lambda **kwargs: {"summary": {}, "charts": []})
    with pytest.raises(ValueError, match="not configured"):
        service.start(
            experiment="volume",
            token="",
            params={},
            sample={},
            mode="demo",
        )


def test_runner_without_cancel_kwarg_still_works(tmp_path) -> None:
    def legacy_runner(experiment, token, params, sample, on_phase=None):
        return {"summary": {"legacy": True}, "charts": [], "message": None}

    service = build_service(tmp_path, legacy_runner)
    run = service.start(experiment="volume", token="", params={}, sample={})
    assert wait_terminal(service, run.id).summary == {"legacy": True}


def test_run_dict_serializes_canceled_and_mode() -> None:
    now = utc_now()
    run = Run(
        id="r",
        experiment="volume",
        status=CANCELED,
        created_at=now,
        updated_at=now,
        mode="demo",
    )
    payload = run.to_dict()
    assert payload["status"] == "canceled"
    assert payload["mode"] == "demo"
    restored = Run.from_dict(payload)
    assert restored.status == CANCELED
    assert restored.is_terminal is True


def test_run_mode_defaults_to_live_for_old_files(tmp_path) -> None:
    store = FileRunStore(tmp_path / "runs")
    now = utc_now()
    run = Run(
        id="old",
        experiment="volume",
        status="done",
        created_at=now,
        updated_at=now,
    )
    store.save(run)
    payload_path = next((tmp_path / "runs").glob("*/run.json"))
    import json

    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    payload.pop("mode", None)
    payload_path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = store.get("old")
    assert loaded is not None
    assert loaded.mode == "live"
