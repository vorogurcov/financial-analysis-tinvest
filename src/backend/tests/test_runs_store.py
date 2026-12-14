"""Tests for file-backed run persistence and the run service."""

from __future__ import annotations

from datetime import timedelta
import json
import socket
import threading
import time

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import Run, TERMINAL_STATUSES, utc_now
from tinvest.runs.service import RunService
from tinvest.runs import service as service_module
from tinvest.runs.store import FileRunStore


def make_run(
    run_id: str,
    *,
    experiment: str = "distribution",
    status: str = "done",
    created_at=None,
    **fields,
) -> Run:
    now = created_at or utc_now()
    return Run(
        id=run_id,
        experiment=experiment,
        status=status,
        created_at=now,
        updated_at=now,
        **fields,
    )


def wait_terminal(service: RunService, run_id: str, timeout: float = 3.0) -> Run:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = service.get(run_id)
        if run is not None and run.status in TERMINAL_STATUSES:
            return run
        time.sleep(0.005)
    raise AssertionError(f"run {run_id} did not finish")


def test_roundtrip_and_atomic_write(tmp_path):
    store = FileRunStore(tmp_path)
    run = make_run(
        "run-1",
        params={"window": 63},
        sample={"lookback_days": 1095},
        summary={"mean": float("nan"), "pairs": 12},
        charts=[{"id": "regimes", "kind": "bar", "values": [1.0, float("inf")]}],
    )

    store.save(run)
    files = list(tmp_path.glob("*/run.json"))
    assert len(files) == 1
    assert not list(tmp_path.glob("*/*.tmp"))

    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["summary"]["mean"] is None
    assert payload["charts"][0]["values"][1] is None

    loaded = store.get("run-1")
    assert loaded is not None
    assert loaded.params == {"window": 63}
    assert loaded.summary == {"mean": None, "pairs": 12}
    assert loaded.sample == {"lookback_days": 1095}


def test_list_orders_filters_and_paginates(tmp_path):
    store = FileRunStore(tmp_path)
    base = utc_now()
    store.save(make_run("old", created_at=base - timedelta(days=2)))
    store.save(make_run("new", created_at=base))
    store.save(
        make_run(
            "volume",
            experiment="volume",
            status="error",
            created_at=base - timedelta(days=1),
        )
    )

    assert [run.id for run in store.list()] == ["new", "volume", "old"]
    assert [run.id for run in store.list(experiment="volume")] == ["volume"]
    assert [run.id for run in store.list(status="error")] == ["volume"]
    assert [run.id for run in store.list(limit=1, offset=1)] == ["volume"]
    assert [run.id for run in store.list(limit=None)] == ["new", "volume", "old"]


def test_list_sees_runs_written_by_another_store(tmp_path):
    reader = FileRunStore(tmp_path)
    assert reader.list() == []

    FileRunStore(tmp_path).save(make_run("external"))
    assert [run.id for run in reader.list()] == ["external"]


def test_corrupt_file_is_skipped(tmp_path):
    store = FileRunStore(tmp_path)
    store.save(make_run("good"))
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "run.json").write_text("{not json", encoding="utf-8")
    wrong_shape = tmp_path / "wrong-shape"
    wrong_shape.mkdir()
    (wrong_shape / "run.json").write_text("[]", encoding="utf-8")

    assert [run.id for run in store.list()] == ["good"]
    assert store.get("missing") is None


def test_service_persists_done_result_and_reloads(tmp_path):
    def fake_runner(**kwargs):
        kwargs["on_phase"]("preparing_sample")
        kwargs["on_phase"]("running")
        return {
            "summary": {"mean": 0.4},
            "charts": [{"id": "regimes", "kind": "bar"}],
            "message": None,
            "sample_meta": {"fingerprint": "sha256:abc", "n_tickers": 3},
        }

    service = RunService(
        FileRunStore(tmp_path),
        fake_runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "deadbeef", True),
    )
    run = service.start(
        experiment="distribution",
        token="token",
        params={"window": 63},
        sample={"lookback_days": 30},
    )
    finished = wait_terminal(service, run.id)

    assert finished.status == "done"
    assert finished.summary == {"mean": 0.4}
    assert finished.charts == [{"id": "regimes", "kind": "bar"}]
    assert finished.sample_fingerprint == "sha256:abc"
    assert finished.git_branch == "main"
    assert finished.git_commit == "deadbeef"
    assert finished.git_dirty is True
    assert finished.started_at is not None
    assert finished.finished_at is not None

    reloaded = FileRunStore(tmp_path).get(run.id)
    assert reloaded is not None
    assert reloaded.status == "done"
    assert reloaded.params == {"window": 63}
    assert reloaded.sample["lookback_days"] == 30
    assert reloaded.sample["start_date"] and reloaded.sample["end_date"]
    assert [item.id for item in FileRunStore(tmp_path).list()] == [run.id]


def test_service_persists_before_execution_and_queues_second_run(tmp_path):
    started = threading.Event()
    release = threading.Event()

    def blocking_runner(**kwargs):
        started.set()
        release.wait(timeout=3.0)
        return {"summary": {}, "charts": [], "message": None}

    service = RunService(
        FileRunStore(tmp_path),
        blocking_runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )
    try:
        first = service.start(
            experiment="distribution",
            token="token",
            params={},
            sample={"lookback_days": 30},
        )
        assert started.wait(timeout=2.0)
        # The record exists on disk while the runner is still busy.
        assert FileRunStore(tmp_path).get(first.id) is not None

        # A second start is accepted and queued instead of failing with 409.
        second = service.start(
            experiment="volume",
            token="token",
            params={},
            sample={"lookback_days": 30},
        )
        assert second.status == "queued"
        assert FileRunStore(tmp_path).get(second.id).status == "queued"  # type: ignore[union-attr]
        assert service.active() is not None
        assert service.active().id == first.id  # type: ignore[union-attr]
    finally:
        release.set()

    wait_terminal(service, first.id)
    wait_terminal(service, second.id)
    assert service.active() is None


def test_service_marks_failed_run(tmp_path):
    def failing_runner(**kwargs):
        raise ValueError("boom")

    service = RunService(
        FileRunStore(tmp_path),
        failing_runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )
    run = service.start(
        experiment="distribution",
        token="token",
        params={},
        sample={"lookback_days": 30},
    )
    finished = wait_terminal(service, run.id)

    assert finished.status == "error"
    assert "boom" in (finished.error or "")
    assert finished.finished_at is not None
    assert FileRunStore(tmp_path).get(run.id).status == "error"


def test_recover_closes_runs_owned_by_dead_process(tmp_path, monkeypatch):
    store = FileRunStore(tmp_path)
    store.save(
        make_run(
            "stale",
            status="running",
            owner_host=socket.gethostname(),
            owner_pid=4321,
        )
    )
    monkeypatch.setattr(service_module, "_pid_alive", lambda pid: False)

    service = RunService(
        store,
        lambda **kwargs: {},
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )
    assert service.recover() == 1

    recovered = service.get("stale")
    assert recovered is not None
    assert recovered.status == "error"
    assert recovered.finished_at is not None
    assert "interrupted" in (recovered.error or "")
    assert FileRunStore(tmp_path).get("stale").status == "error"


def test_recover_skips_live_and_foreign_owners(tmp_path, monkeypatch):
    store = FileRunStore(tmp_path)
    store.save(
        make_run(
            "live",
            status="running",
            owner_host=socket.gethostname(),
            owner_pid=4321,
        )
    )
    store.save(
        make_run(
            "foreign",
            status="running",
            owner_host="another-host",
            owner_pid=4321,
        )
    )
    monkeypatch.setattr(service_module, "_pid_alive", lambda pid: True)

    service = RunService(
        store,
        lambda **kwargs: {},
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
    )
    assert service.recover() == 0
    assert service.get("live").status == "running"
    assert service.get("foreign").status == "running"


def test_summary_dict_drops_heavy_payload():
    run = make_run("heavy", summary={"n": 1}, charts=[{"id": "x"}])

    light = run.to_summary_dict()
    assert "summary" not in light
    assert "charts" not in light
    assert light["has_result"] is True


def test_sample_meta_fingerprint_is_stable_and_sensitive():
    from types import SimpleNamespace

    import pandas as pd

    from tinvest.execution import sample_meta

    panel = pd.DataFrame(
        {
            "ticker": ["A", "A", "B"],
            "time": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-01"], utc=True),
        }
    )
    first = sample_meta(SimpleNamespace(panel=panel))
    assert first == sample_meta(SimpleNamespace(panel=panel))
    assert first["n_tickers"] == 2
    assert first["n_rows"] == 3
    assert first["fingerprint"].startswith("sha256:")

    smaller = sample_meta(SimpleNamespace(panel=panel.iloc[:-1]))
    assert smaller["fingerprint"] != first["fingerprint"]
