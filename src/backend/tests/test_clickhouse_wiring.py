"""The runner decorator: disabled, fatal and artifact-forwarding policies."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from tinvest.clickhouse import wiring
from tinvest.clickhouse.config import ClickHouseSettings
from tinvest.clickhouse.errors import ClickHouseError


def test_disabled_store_adds_nothing(make_bundle) -> None:
    bundle = make_bundle()
    seen: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](bundle)
        return {"summary": {}, "charts": [], "message": None}

    wrapped = wiring.with_analytics_store(runner)
    result = wrapped(
        experiment="volume",
        token="t",
        params={},
        sample={},
        on_artifact=seen.append,
    )

    assert "artifacts" not in result
    assert seen == []


def test_publication_failure_is_recorded_and_the_run_continues(
    make_bundle, monkeypatch
) -> None:
    bundle = make_bundle()
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wiring, "publish_sample", lambda *a, **k: (_ for _ in ()).throw(ClickHouseError("boom"))
    )
    monkeypatch.setattr(
        wiring, "clickhouse_settings", lambda: ClickHouseSettings(host="h")
    )

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](bundle)
        return {"summary": {"ok": True}, "charts": [], "message": None}

    result = wiring.with_analytics_store(runner)(
        experiment="volume",
        token="t",
        params={},
        sample={},
        on_artifact=seen.append,
    )

    assert result["summary"] == {"ok": True}
    assert len(result["artifacts"]) == 1
    artifact = result["artifacts"][0]
    assert artifact["kind"] == "clickhouse"
    assert artifact["status"] == "error"
    assert "boom" in artifact["error"]
    assert seen == result["artifacts"]


def test_required_store_turns_a_failure_into_a_run_error(make_bundle, monkeypatch) -> None:
    monkeypatch.setattr(
        wiring, "publish_sample", lambda *a, **k: (_ for _ in ()).throw(ClickHouseError("boom"))
    )
    monkeypatch.setattr(
        wiring,
        "clickhouse_settings",
        lambda: ClickHouseSettings(host="h", required=True),
    )

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](make_bundle())
        return {"summary": {}, "charts": [], "message": None}

    with pytest.raises(ClickHouseError):
        wiring.with_analytics_store(runner)(
            experiment="volume", token="t", params={}, sample={}
        )


def test_runner_receives_on_sample_and_not_on_artifact(make_bundle) -> None:
    captured: dict[str, Any] = {}

    def runner(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"summary": {}, "charts": [], "message": None}

    wiring.with_analytics_store(runner)(
        experiment="volume", token="t", params={}, sample={}
    )

    assert callable(captured["on_sample"])
    assert "on_artifact" not in captured
    assert captured["experiment"] == "volume"


def test_wrapper_keeps_the_artifact_callback_in_its_signature() -> None:
    def runner(**kwargs: Any) -> dict[str, Any]:
        return {}

    wrapped = wiring.with_analytics_store(runner)
    parameters = inspect.signature(wrapped).parameters

    assert "on_artifact" in parameters
    assert "on_sample" not in parameters
    assert wrapped.__name__ == "runner"


def test_artifacts_are_appended_to_the_run_result(make_bundle, monkeypatch) -> None:
    artifact = {"kind": "clickhouse", "table": "panel_daily", "rows": 3, "status": "written"}
    monkeypatch.setattr(wiring, "publish_sample", lambda *a, **k: [artifact])
    seen: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](make_bundle())
        return {"summary": {}, "charts": [], "message": None, "artifacts": [{"existing": True}]}

    result = wiring.with_analytics_store(runner)(
        experiment="volume", token="t", params={}, sample={}, on_artifact=seen.append
    )

    assert result["artifacts"] == [{"existing": True}, artifact]
    assert seen == [artifact]
