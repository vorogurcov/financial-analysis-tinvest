"""The runner decorator: the sample artifacts are forwarded, nothing else.

The snapshot has a single writer (``MarketService``), so the decorator must not
publish, must not read the ClickHouse settings and must not decide a policy: it
only forwards ``bundle.artifacts`` to the run record.
"""

from __future__ import annotations

import inspect
from typing import Any

from tinvest.clickhouse import wiring


def test_bundle_without_artifacts_adds_nothing(make_bundle) -> None:
    seen: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](make_bundle())
        return {"summary": {}, "charts": [], "message": None}

    result = wiring.with_analytics_store(runner)(
        experiment="volume",
        token="t",
        params={},
        sample={},
        on_artifact=seen.append,
    )

    assert "artifacts" not in result
    assert seen == []


def test_artifacts_are_forwarded_to_the_callback_and_the_result(make_bundle) -> None:
    artifact = {"kind": "clickhouse", "table": "panel_daily", "rows": 3}
    bundle = make_bundle()
    bundle.artifacts = [artifact]
    seen: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_sample"](bundle)
        return {"summary": {}, "charts": [], "message": None, "artifacts": [{"existing": True}]}

    result = wiring.with_analytics_store(runner)(
        experiment="volume",
        token="t",
        params={},
        sample={},
        on_artifact=seen.append,
    )

    assert result["artifacts"] == [{"existing": True}, artifact]
    assert seen == [artifact]


def test_runner_receives_on_sample_on_artifact_and_results_dir(make_bundle) -> None:
    captured: dict[str, Any] = {}

    def runner(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"summary": {}, "charts": [], "message": None}

    wiring.with_analytics_store(runner)(
        experiment="volume",
        token="t",
        params={},
        sample={},
        results_dir="/tmp/results/run",
    )

    assert callable(captured["on_sample"])
    assert callable(captured["on_artifact"])
    assert captured["results_dir"] == "/tmp/results/run"
    assert captured["experiment"] == "volume"


def test_real_charts_artifact_is_forwarded_and_not_duplicated() -> None:
    artifact = {
        "kind": "real_charts",
        "status": "written",
        "path": "/tmp/results/run",
        "files": ["task1_qq.png"],
        "n_files": 1,
    }
    seen: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> dict[str, Any]:
        kwargs["on_artifact"](artifact)
        return {
            "summary": {},
            "charts": [],
            "message": None,
            "artifacts": [dict(artifact)],
        }

    result = wiring.with_analytics_store(runner)(
        experiment="volume",
        token="t",
        params={},
        sample={},
        on_artifact=seen.append,
    )

    assert result["artifacts"] == [artifact]
    assert seen == [artifact]


def test_wrapper_keeps_the_artifact_callback_in_its_signature() -> None:
    def runner(**kwargs: Any) -> dict[str, Any]:
        return {}

    wrapped = wiring.with_analytics_store(runner)
    parameters = inspect.signature(wrapped).parameters

    assert "on_artifact" in parameters
    assert "on_sample" not in parameters
    assert "results_dir" in parameters
    assert wrapped.__name__ == "runner"


def test_the_decorator_no_longer_publishes() -> None:
    # The single-writer rule is mechanical: the module has no publisher at all.
    assert not hasattr(wiring, "publish_sample")
    assert not hasattr(wiring, "clickhouse_settings")
    assert not hasattr(wiring, "ClickHouseError")
