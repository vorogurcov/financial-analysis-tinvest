"""Experiment execution that does not depend on a transport layer.

Re-exports the runner, the sample cache and the leaf value objects, but
**lazily** (PEP 562). The eager version pulled the runner on any submodule
import, which would reopen the very cycle the leaf
:mod:`tinvest.execution.model` exists to break:

``execution.sample`` → ``market.service`` → ``clickhouse.publish`` →
``execution.model``

Importing ``tinvest.execution.model`` executes this package first; with eager
imports it would immediately import the runner, the runner imports the cache,
the cache imports the service, and the service imports a partially initialized
``clickhouse.publish``. ``__getattr__`` keeps every public name working
(``from tinvest.execution import run_experiment``) without that side effect.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "CancelToken": ("tinvest.common.cancel", "CancelToken"),
    "RunCancelled": ("tinvest.common.cancel", "RunCancelled"),
    "SampleBundle": ("tinvest.execution.model", "SampleBundle"),
    "SampleCache": ("tinvest.execution.sample", "SampleCache"),
    "SampleKey": ("tinvest.execution.model", "SampleKey"),
    "run_experiment": ("tinvest.execution.runner", "run_experiment"),
    "sample_cache": ("tinvest.execution.sample", "sample_cache"),
    "sample_meta": ("tinvest.execution.model", "sample_meta"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute = _EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
