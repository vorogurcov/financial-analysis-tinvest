"""RunService: period normalization, save flag/session persistence, results paths."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import time

import pytest

from tinvest.common.paths import launch_results_root
from tinvest.execution.figures import run_folder_name, session_folder_name, slugify_name
from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import Run, TERMINAL_STATUSES
from tinvest.runs.service import RunService, _invoke_runner
from tinvest.runs.store import FileRunStore


def _wait(service: RunService, run_id: str, timeout: float = 3.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.005)
    raise AssertionError("run did not finish")


def _service(tmp_path: Path, runner, **kwargs) -> RunService:
    runners = kwargs.pop("runners", None)
    if runners is not None:
        return RunService(
            FileRunStore(tmp_path / "runs"),
            runners=runners,
            root=tmp_path,
            git_reader=lambda root: GitInfo("main", "abc", False),
            results_root=tmp_path / "results",
            **kwargs,
        )
    return RunService(
        FileRunStore(tmp_path / "runs"),
        runner=runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
        results_root=tmp_path / "results",
        **kwargs,
    )


def test_enqueue_normalizes_period_dates_and_rejects_invalid(tmp_path: Path) -> None:
    service = _service(tmp_path, lambda **kwargs: {"summary": {}, "charts": [], "message": None})
    run = service.enqueue(
        experiment="volume",
        token="t",
        params={},
        sample={"start_date": "01.02.2024", "end_date": "10.02.2024", "lookback_days": 30},
    )
    assert run.sample["start_date"] == "2024-02-01"
    assert run.sample["end_date"] == "2024-02-10"
    assert run.sample["lookback_days"] == 30
    with pytest.raises(ValueError):
        service.enqueue(
            experiment="volume",
            token="t",
            params={},
            sample={"start_date": "2024-02-10", "end_date": "2024-02-01"},
        )


def test_default_dates_are_persisted_at_enqueue(tmp_path: Path) -> None:
    service = _service(tmp_path, lambda **kwargs: {"summary": {}, "charts": [], "message": None})
    run = service.enqueue(experiment="volume", token="t", params={}, sample={})
    assert run.sample["start_date"] and run.sample["end_date"]
    start = date.fromisoformat(run.sample["start_date"])
    end = date.fromisoformat(run.sample["end_date"])
    assert (end - start).days == 730


def test_results_dir_is_deterministic_from_run_fields(tmp_path: Path) -> None:
    captured: dict = {}

    def runner(**kwargs):
        captured["results_dir"] = kwargs.get("results_dir")
        assert not kwargs["results_dir"].exists()  # lazy: service never mkdirs
        return {"summary": {}, "charts": [], "message": None}

    service = _service(tmp_path, runner)
    run = service.start(
        experiment="volume",
        token="t",
        params={},
        sample={"start_date": "2024-01-01", "end_date": "2024-02-01"},
        chat_id="abcdef12-3456-7890-abcd-ef1234567890",
        session_name="Мой чат",
        save_charts=True,
    )
    finished = _wait(service, run.id)
    expected = (
        tmp_path
        / "results"
        / session_folder_name("abcdef12-3456-7890-abcd-ef1234567890", "Мой чат")
        / run_folder_name(finished.created_at, "volume", finished.id)
    )
    assert captured["results_dir"] == expected
    assert expected.parts[-2] == "Мой_чат_abcdef12"
    assert not expected.exists()
    assert finished.save_charts is True
    assert finished.session_name == "Мой чат"


def test_save_charts_false_skips_results_dir_and_mkdir(tmp_path: Path) -> None:
    captured: dict = {}

    def runner(**kwargs):
        captured["results_dir"] = kwargs.get("results_dir")
        return {"summary": {}, "charts": [], "message": None}

    service = _service(tmp_path, runner)
    run = service.start(
        experiment="volume",
        token="t",
        params={},
        sample={},
        chat_id="chat-1",
        save_charts=False,
        session_name="x",
    )
    finished = _wait(service, run.id)
    assert captured["results_dir"] is None
    assert not (tmp_path / "results").exists()
    assert finished.save_charts is False


def test_results_dir_is_stripped_for_strict_runner(tmp_path: Path) -> None:
    def strict(experiment, token, params, sample, on_phase=None):
        return {"summary": {"ok": True}, "charts": [], "message": None}

    service = _service(tmp_path, strict)
    run = service.start(experiment="volume", token="t", params={}, sample={})
    finished = _wait(service, run.id)
    assert finished.status == "done"
    assert finished.summary == {"ok": True}


def test_invoke_runner_strips_results_dir_for_strict_signature() -> None:
    captured = {}

    def strict(experiment, token, params, sample, on_phase=None):
        captured["experiment"] = experiment
        return {"ok": True}

    assert _invoke_runner(
        strict,
        experiment="volume",
        token="t",
        params={},
        sample={},
        results_dir=Path("/tmp/x"),
    ) == {"ok": True}
    assert captured == {"experiment": "volume"}


def test_run_model_roundtrip_and_old_schema_defaults() -> None:
    now = datetime.now(timezone.utc)
    run = Run(
        id="r",
        experiment="volume",
        status="done",
        created_at=now,
        updated_at=now,
        save_charts=False,
        session_name="chat",
    )
    payload = run.to_dict()
    assert payload["schema_version"] == 3
    assert payload["save_charts"] is False
    assert payload["session_name"] == "chat"
    loaded = Run.from_dict(payload)
    assert loaded.save_charts is False
    assert loaded.session_name == "chat"

    old = {
        "id": "old",
        "experiment": "volume",
        "status": "done",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    old_run = Run.from_dict(old)
    assert old_run.save_charts is True
    assert old_run.session_name is None


def test_queued_recover_preserves_save_charts_flag(tmp_path: Path) -> None:
    store = FileRunStore(tmp_path / "runs")
    now = datetime.now(timezone.utc)
    queued = Run(
        id="queued-run",
        experiment="volume",
        status="queued",
        created_at=now,
        updated_at=now,
        mode="demo",
        save_charts=False,
        session_name="old-chat",
    )
    store.save(queued)
    captured: dict = {}

    def runner(**kwargs):
        captured["results_dir"] = kwargs.get("results_dir")
        captured["save_charts"] = kwargs
        return {"summary": {}, "charts": [], "message": None}

    service = _service(tmp_path, runner, runners={"demo": runner}, mode="demo")
    assert service.recover() == 0
    assert service.advance() is not None
    finished = _wait(service, "queued-run")
    assert finished.status == "done"
    assert finished.save_charts is False
    assert finished.session_name == "old-chat"
    assert captured["results_dir"] is None


def test_slug_and_folder_rules() -> None:
    assert slugify_name("my chat!!") == "my_chat"
    assert slugify_name("CON") != "CON"
    assert slugify_name("..") == ""
    assert len(slugify_name("x" * 100)) <= 40
    assert session_folder_name(None, "x") == "api"
    assert session_folder_name("abcdef12-3456", None) == "abcdef12"
    assert session_folder_name("abcdef12-3456", "My Chat") == "My_Chat_abcdef12"
    stamp = datetime(2026, 12, 14, 10, 45, 2, tzinfo=timezone.utc)
    assert run_folder_name(stamp, "correlation", "ab12cd34ef56") == "20261214_134502_correlation_ab12cd34"


def test_launch_results_root_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RESULTS_DIR", str(tmp_path / "custom"))
    assert launch_results_root() == (tmp_path / "custom").resolve()
    monkeypatch.delenv("TINVEST_RESULTS_DIR")
    monkeypatch.chdir(tmp_path)
    assert launch_results_root() == (tmp_path / "results").resolve()
    service = _service(tmp_path, lambda **kwargs: {})
    assert service.results_root == (tmp_path / "results")
