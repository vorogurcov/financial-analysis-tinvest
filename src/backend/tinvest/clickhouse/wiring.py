"""Wire the ClickHouse publisher into a runner without touching the runner.

The decorated callable keeps the public runner signature (including
``on_artifact``) and only registers an ``on_sample`` callback. No connection is
made at decoration time: the actual decision happens inside the runner thread,
after the sample is built, and is skipped entirely when the store is disabled.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from tinvest.clickhouse.config import clickhouse_settings
from tinvest.clickhouse.errors import ClickHouseError
from tinvest.clickhouse.publish import publish_sample
from tinvest.common.cancel import CancelToken
from tinvest.execution.sample import SampleBundle

logger = logging.getLogger(__name__)

RunnerFn = Callable[..., dict[str, Any]]


def with_analytics_store(runner: RunnerFn) -> RunnerFn:
    """Wrap a runner so each built sample is published to ClickHouse.

    No connection is made here: the decorator only registers a callback; the
    actual decision happens inside the runner thread, after the sample is built.
    """

    def wrapped(
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        on_phase: Callable[[str], None] | None = None,
        cancel: CancelToken | None = None,
        on_artifact: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        artifacts: list[dict[str, Any]] = []

        def record(artifact: dict[str, Any]) -> None:
            artifacts.append(artifact)
            if on_artifact is not None:
                on_artifact(artifact)

        def on_sample(bundle: SampleBundle) -> None:
            try:
                for artifact in publish_sample(bundle):
                    record(artifact)
            except ClickHouseError as exc:
                logger.exception("ClickHouse publication failed")
                record(
                    {
                        "kind": "clickhouse",
                        "status": "error",
                        "error": str(exc)[:500],
                    }
                )
                settings = clickhouse_settings()
                if settings is not None and settings.required:
                    raise

        result = runner(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            on_phase=on_phase,
            cancel=cancel,
            on_sample=on_sample,
        )
        if artifacts:
            result.setdefault("artifacts", []).extend(artifacts)
        return result

    # Deliberately not functools.wraps: it sets __wrapped__ and makes
    # inspect.signature() return the inner runner's signature, which lacks
    # on_artifact, so RunService would drop the live artifact callback.
    wrapped.__name__ = getattr(runner, "__name__", "wrapped")
    wrapped.__qualname__ = getattr(runner, "__qualname__", "wrapped")
    wrapped.__doc__ = getattr(runner, "__doc__", None)
    return wrapped


__all__ = ["RunnerFn", "with_analytics_store"]
