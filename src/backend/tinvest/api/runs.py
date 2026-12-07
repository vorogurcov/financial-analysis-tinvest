"""HTTP-facing wiring for experiment execution and run persistence."""

from __future__ import annotations

from tinvest.execution import run_experiment
from tinvest.runs.models import Run as RunRecord
from tinvest.runs.service import RunManager, RunService
from tinvest.runs.store import FileRunStore

run_manager = RunService(store=FileRunStore(), runner=run_experiment)

__all__ = ["RunManager", "RunRecord", "RunService", "run_manager"]
