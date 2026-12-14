"""Market-artifact forwarding for the live run.

``wiring`` no longer publishes anything: the ClickHouse sample snapshot has a
single writer, :class:`tinvest.market.service.MarketService`. ``build_sample``
writes the snapshot and reads it back; the cache stores the result with the
artifacts it produced. This decorator only forwards those artifacts to the run
record, which removes the whole class of "two writers of one snapshot" errors
(the old decorator could publish a *different* sample because it recomputed the
content id from a bundle the service had already changed).

No connection is made at decoration time, and a bundle without artifacts (a
demo bundle, or a test double) adds nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tinvest.common.cancel import CancelToken
from tinvest.execution.model import SampleBundle

RunnerFn = Callable[..., dict[str, Any]]


def with_analytics_store(runner: RunnerFn) -> RunnerFn:
    """Wrap a runner so sample and chart artifacts reach the run record once."""

    def wrapped(
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        on_phase: Callable[[str], None] | None = None,
        cancel: CancelToken | None = None,
        on_artifact: Callable[[dict[str, Any]], None] | None = None,
        results_dir: Any = None,
    ) -> dict[str, Any]:
        artifacts: list[dict[str, Any]] = []

        def emit(artifact: dict[str, Any]) -> None:
            item = dict(artifact)
            artifacts.append(item)
            if on_artifact is not None:
                on_artifact(dict(item))

        def on_sample(bundle: SampleBundle) -> None:
            for artifact in bundle.artifacts or []:
                emit(dict(artifact))

        result = runner(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            on_phase=on_phase,
            cancel=cancel,
            on_sample=on_sample,
            on_artifact=emit,
            results_dir=results_dir,
        )
        reported = list(result.get("artifacts") or [])
        for item in artifacts:
            if item not in reported:
                reported.append(item)
        if reported:
            result["artifacts"] = reported
        return result

    # Deliberately not functools.wraps: it sets __wrapped__ and makes
    # inspect.signature() return the inner runner's signature, which lacks
    # on_artifact/results_dir, so RunService would drop the live callbacks.
    wrapped.__name__ = getattr(runner, "__name__", "wrapped")
    wrapped.__qualname__ = getattr(runner, "__qualname__", "wrapped")
    wrapped.__doc__ = getattr(runner, "__doc__", None)
    return wrapped


__all__ = ["RunnerFn", "with_analytics_store"]
