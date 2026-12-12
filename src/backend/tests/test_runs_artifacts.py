"""RunService artifacts: written as soon as they exist and never lost."""

from __future__ import annotations

import threading
import time
from typing import Any

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import CANCELED, DONE, ERROR, TERMINAL_STATUSES, Run
from tinvest.runs.service import RunService, _invoke_runner
from tinvest.runs.store import FileRunStore

ARTIFACT = {"kind": "clickhouse", "table": "panel_daily", "rows": 3, "status": "written"}


def wait_terminal(service: RunService, run_id: str, timeout: float = 3.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.005)
    raise AssertionError(f"run {run_id} did not finish")


def build_service(tmp_path, runner) -> RunService:
    return RunService(
        FileRunStore(tmp_path / "runs"),
        runner=runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
    )


def test_artifact_is_persisted_when_the_run_later_fails(tmp_path) -> None:
    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_artifact"](ARTIFACT)
        raise RuntimeError("analytics blew up")

    service = build_service(tmp_path, runner)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    finished = wait_terminal(service, run.id)

    assert finished.status == ERROR
    assert finished.artifacts == [ARTIFACT]
    persisted = FileRunStore(tmp_path / "runs").get(run.id)
    assert persisted is not None
    assert persisted.artifacts == [ARTIFACT]


def test_artifact_survives_cancellation(tmp_path) -> None:
    started = threading.Event()

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_artifact"](ARTIFACT)
        kwargs["on_phase"]("running")
        started.set()
        cancel = kwargs["cancel"]
        while True:
            time.sleep(0.005)
            cancel.check()

    service = build_service(tmp_path, runner)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    assert started.wait(2.0)
    assert service.cancel(run.id) is True

    finished = wait_terminal(service, run.id)

    assert finished.status == CANCELED
    assert finished.artifacts == [ARTIFACT]


def test_finish_keeps_artifacts_streamed_by_the_callback(tmp_path) -> None:
    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_artifact"](ARTIFACT)
        return {"summary": {}, "charts": [], "message": None}

    service = build_service(tmp_path, runner)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    finished = wait_terminal(service, run.id)

    assert finished.status == DONE
    assert finished.artifacts == [ARTIFACT]


def test_finish_prefers_artifacts_reported_in_the_result(tmp_path) -> None:
    reported = {"kind": "clickhouse", "table": "market_daily", "rows": 1, "status": "written"}

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_artifact"](ARTIFACT)
        return {
            "summary": {},
            "charts": [],
            "message": None,
            "artifacts": [reported],
        }

    service = build_service(tmp_path, runner)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    finished = wait_terminal(service, run.id)

    assert finished.artifacts == [reported]


def test_runner_without_the_artifact_hook_still_works(tmp_path) -> None:
    def legacy(experiment, token, params, sample, on_phase=None):
        return {"summary": {"legacy": True}, "charts": [], "message": None}

    service = build_service(tmp_path, legacy)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    finished = wait_terminal(service, run.id)

    assert finished.summary == {"legacy": True}
    assert finished.artifacts == []


def test_invoke_runner_strips_optional_kwargs_for_a_strict_signature() -> None:
    captured: dict[str, Any] = {}

    def strict(experiment, token, params, sample, on_phase=None):
        captured.update({"experiment": experiment})
        return {"ok": True}

    result = _invoke_runner(
        strict,
        experiment="volume",
        token="t",
        params={},
        sample={},
        cancel=object(),
        on_phase=None,
        on_artifact=lambda artifact: None,
    )

    assert result == {"ok": True}
    assert captured == {"experiment": "volume"}


def test_invoke_runner_passes_optional_kwargs_to_a_kwargs_runner() -> None:
    captured: dict[str, Any] = {}

    def flexible(**kwargs):
        captured.update(kwargs)
        return {}

    token = object()
    callback = lambda artifact: None  # noqa: E731
    _invoke_runner(
        flexible,
        experiment="volume",
        token="t",
        params={},
        sample={},
        cancel=token,
        on_artifact=callback,
    )

    assert captured["cancel"] is token
    assert captured["on_artifact"] is callback
