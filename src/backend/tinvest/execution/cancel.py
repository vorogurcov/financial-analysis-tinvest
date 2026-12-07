"""Cooperative cancellation for experiment runs.

The flag itself lives in :mod:`tinvest.common.cancel` to keep imports cheap;
this module is the execution-facing re-export. A run is cancelled by setting the
event; long loops poll it at coarse checkpoints and raise ``RunCancelled``.
Nothing kills a thread: work in flight finishes, the next checkpoint aborts.
"""

from __future__ import annotations

from tinvest.common.cancel import CancelToken, RunCancelled

__all__ = ["CancelToken", "RunCancelled"]
