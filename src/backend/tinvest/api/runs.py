"""HTTP-facing wiring for experiment execution and run persistence."""

from __future__ import annotations

import os

from tinvest.clickhouse.wiring import with_analytics_store
from tinvest.execution import run_experiment
from tinvest.runs.models import Run as RunRecord
from tinvest.runs.service import RunManager, RunService
from tinvest.runs.store_factory import build_run_store

# The factory picks PostgreSQL when a DSN is configured and the file store
# otherwise. PostgresRunStore connects lazily, so importing the app never
# requires a reachable database. ``with_analytics_store`` only registers a
# sample callback; it opens no ClickHouse connection until a run publishes.
run_manager = RunService(
    store=build_run_store(),
    runner=with_analytics_store(run_experiment),
    token_provider=lambda: os.getenv("TINVEST_TOKEN", ""),
)

__all__ = ["RunManager", "RunRecord", "RunService", "run_manager"]
