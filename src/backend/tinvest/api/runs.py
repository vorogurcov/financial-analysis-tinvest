"""HTTP-facing wiring for experiment execution and run persistence."""

from __future__ import annotations

from tinvest.execution import run_experiment
from tinvest.runs.models import Run as RunRecord
from tinvest.runs.service import RunManager, RunService
from tinvest.runs.store_factory import build_run_store

# The factory picks PostgreSQL when a DSN is configured and the file store
# otherwise. PostgresRunStore connects lazily, so importing the app never
# requires a reachable database.
run_manager = RunService(store=build_run_store(), runner=run_experiment)

__all__ = ["RunManager", "RunRecord", "RunService", "run_manager"]
