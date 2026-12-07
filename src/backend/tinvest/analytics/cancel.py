"""Cancellation checkpoints for long analytical loops.

The token and the context scope live in :mod:`tinvest.common.cancel`; this
module is the analytics-facing name. It is imported by deep helpers
(``_compute_metrics``, ``_full_sample_pairs``, ``_rolling_windows``, ...) so they
can stop at a coarse checkpoint without taking a cancel parameter.
"""

from __future__ import annotations

from tinvest.common.cancel import (
    CancelToken,
    RunCancelled,
    cancel_scope,
    check_cancel,
    current_token,
)

__all__ = ["CancelToken", "RunCancelled", "cancel_scope", "check_cancel", "current_token"]
