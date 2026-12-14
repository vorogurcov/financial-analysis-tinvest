"""FastAPI application for Tinvest experiments."""

from __future__ import annotations

import logging
import os
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from tinvest.catalog import get_experiment, list_experiments
from tinvest.api.runs import run_manager
from tinvest.clickhouse.catalog import included_tickers
from tinvest.clickhouse.errors import ClickHouseError
from tinvest.common.paths import project_root
from tinvest.execution.period import resolve_period
from tinvest.runs.service import RunService

logger = logging.getLogger(__name__)


class RunRequest(BaseModel):
    experiment: str
    params: dict[str, Any] = Field(default_factory=dict)
    sample: dict[str, Any] | None = None
    # ``None`` keeps the service default (live for the API).
    mode: str | None = None
    # ``None`` falls back to TINVEST_SAVE_REAL_CHARTS (default 1).
    save_charts: bool | None = None


def _load_env() -> None:
    """Load ``src/backend/.env`` for local runs; container env wins."""
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)


def _save_charts_default() -> bool:
    raw = os.getenv("TINVEST_SAVE_REAL_CHARTS", "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _load_token() -> str:
    _load_env()
    token = os.getenv("TINVEST_TOKEN", "").strip()
    if not token:
        raise HTTPException(status_code=500, detail="TINVEST_TOKEN is empty. Set it in .env.")
    return token


def _recovery_is_fatal(service: RunService) -> bool:
    """A PostgreSQL history is part of the product; a file history is not.

    With ``TINVEST_RUN_STORE=file`` (or ``auto`` without a DSN) a broken state
    directory must only be logged: a read-only history may not block the API.
    When PostgreSQL is the resolved store (``postgres``, or ``auto`` with a
    DSN) the history is authoritative, so a failure to open it is a startup
    error rather than a silently empty list.
    """
    return getattr(service.store, "kind", "file") == "postgres"


def create_app(run_service: RunService | None = None) -> FastAPI:
    _load_env()
    manager = run_service or run_manager
    # Close runs left behind by a previous API process so history does not show
    # a permanently "running" job after a restart. A read-only file history
    # must not prevent the API from starting. Queued runs are left intact and
    # the queue then resumes them in FIFO order.
    try:
        manager.recover()
        manager.advance()
    except Exception:
        if _recovery_is_fatal(manager):
            raise
        logger.exception("Could not recover interrupted runs")
    app = FastAPI(title="Tinvest Experiments", version="0.1.0")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/experiments")
    def experiments() -> list[dict[str, Any]]:
        return list_experiments()

    @app.get("/api/tickers")
    def tickers() -> list[dict[str, str]]:
        # The catalog lives in ClickHouse. An unavailable store is a 503 with a
        # text, never ``[]``: an empty list would disguise a misconfiguration
        # as "no instruments".
        try:
            return included_tickers()
        except ClickHouseError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Каталог бумаг недоступен: {exc}",
            ) from exc

    @app.post("/api/runs")
    def start_run(body: RunRequest) -> dict[str, str]:
        experiment = get_experiment(body.experiment)
        if experiment is None:
            raise HTTPException(status_code=404, detail=f"Unknown experiment: {body.experiment}")
        if body.sample is None:
            raise HTTPException(status_code=400, detail="sample parameters are required")
        sample = dict(body.sample)
        try:
            # Early validation for a clear 400; the service normalizes again.
            resolve_period(sample)
            _load_env()
            save_charts = (
                body.save_charts
                if body.save_charts is not None
                else _save_charts_default()
            )
            record = manager.start(
                experiment=body.experiment,
                token=_load_token(),
                params=body.params,
                sample=sample,
                mode=body.mode,
                save_charts=save_charts,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        # A second request while one run is executing is accepted and queued:
        # the caller can poll the status like for any other run.
        return {"run_id": record.id, "status": record.status}

    @app.get("/api/runs")
    def list_runs(
        limit: int = 50,
        offset: int = 0,
        experiment: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        limit = max(1, min(limit, 500))
        offset = max(0, offset)
        records = manager.list(
            limit=limit,
            offset=offset,
            experiment=experiment,
            status=status,
        )
        return {
            "runs": [record.to_summary_dict() for record in records],
            "total": manager.count(experiment=experiment, status=status),
            "limit": limit,
            "offset": offset,
        }

    # Declared before /api/runs/{run_id}, otherwise "active" is treated as an id.
    @app.get("/api/runs/active")
    def active_run() -> dict[str, Any] | None:
        record = manager.active()
        return record.to_dict() if record is not None else None

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str) -> dict[str, Any]:
        record = manager.get(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if not manager.cancel(run_id):
            raise HTTPException(
                status_code=409,
                detail="Run is not active or queued and cannot be cancelled",
            )
        return {"run_id": run_id, "canceled": True}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        record = manager.get(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return record.to_dict()

    return app


app = create_app()
