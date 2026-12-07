"""Backward-compatible re-export; experiment execution lives in ``tinvest.execution``."""

from tinvest.execution.runner import run_experiment, sample_meta

__all__ = ["run_experiment", "sample_meta"]
