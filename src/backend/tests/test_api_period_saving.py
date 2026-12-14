"""API: normalized dates, 400 on invalid period, save_charts override/env."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import TERMINAL_STATUSES
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore


def _wait(client: TestClient, run_id: str, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = client.get(f"/api/runs/{run_id}").json()
        if payload["status"] in TERMINAL_STATUSES:
            return payload
        time.sleep(0.005)
    raise AssertionError("run did not finish")


def _service(tmp_path) -> RunService:
    def runner(**kwargs):
        return {"summary": {}, "charts": [], "message": None}

    return RunService(
        FileRunStore(tmp_path / "runs"),
        runner=runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo(),
        results_root=tmp_path / "results",
    )


def _client(tmp_path, service=None):
    from tinvest.api.app import create_app

    return TestClient(create_app(service or _service(tmp_path)))


def test_experiments_expose_date_sample_fields(tmp_path) -> None:
    response = _client(tmp_path).get("/api/experiments")
    assert response.status_code == 200
    fields = {field["name"]: field for field in response.json()[0]["sample_fields"]}
    assert fields["start_date"]["type"] == "date"
    assert fields["end_date"]["type"] == "date"
    assert fields["min_bars"]["help"] == "Минимум баров на тикер внутри выбранного периода"


def test_run_normalizes_dates_into_persisted_sample(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_TOKEN", "t")
    client = _client(tmp_path)
    response = client.post(
        "/api/runs",
        json={
            "experiment": "volume",
            "params": {},
            "sample": {
                "start_date": "01.02.2024",
                "end_date": "10.02.2024",
                "lookback_days": 30,
            },
        },
    )
    assert response.status_code == 200
    run_id = response.json()["run_id"]
    finished = _wait(client, run_id)
    assert finished["sample"]["start_date"] == "2024-02-01"
    assert finished["sample"]["end_date"] == "2024-02-10"
    assert finished["sample"]["lookback_days"] == 30


def test_invalid_period_returns_400(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_TOKEN", "t")
    client = _client(tmp_path)
    response = client.post(
        "/api/runs",
        json={
            "experiment": "volume",
            "params": {},
            "sample": {"start_date": "2024-02-10", "end_date": "2024-02-01"},
        },
    )
    assert response.status_code == 400
    assert "Начало" in response.json()["detail"]


def test_save_charts_body_overrides_env(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_TOKEN", "t")
    monkeypatch.setenv("TINVEST_SAVE_REAL_CHARTS", "1")
    client = _client(tmp_path)

    response = client.post(
        "/api/runs",
        json={
            "experiment": "volume",
            "params": {},
            "sample": {"start_date": "2024-01-01", "end_date": "2024-02-01"},
            "save_charts": False,
        },
    )
    finished = _wait(client, response.json()["run_id"])
    assert finished["save_charts"] is False


@pytest.mark.parametrize("value", ["0", "false", "off", "no", "FALSE"])
def test_save_charts_env_false(tmp_path, monkeypatch, value: str) -> None:
    monkeypatch.setenv("TINVEST_TOKEN", "t")
    monkeypatch.setenv("TINVEST_SAVE_REAL_CHARTS", value)
    client = _client(tmp_path)
    response = client.post(
        "/api/runs",
        json={
            "experiment": "volume",
            "params": {},
            "sample": {"start_date": "2024-01-01", "end_date": "2024-02-01"},
        },
    )
    finished = _wait(client, response.json()["run_id"])
    assert finished["save_charts"] is False


def test_save_charts_defaults_to_true(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_TOKEN", "t")
    monkeypatch.delenv("TINVEST_SAVE_REAL_CHARTS", raising=False)
    client = _client(tmp_path)
    response = client.post(
        "/api/runs",
        json={
            "experiment": "volume",
            "params": {},
            "sample": {"start_date": "2024-01-01", "end_date": "2024-02-01"},
        },
    )
    finished = _wait(client, response.json()["run_id"])
    assert finished["save_charts"] is True
