"""Application service for experiment runs.

The service is the shared entry point for the HTTP API today and for the TUI
and a future MCP adapter tomorrow. It owns single-flight execution, persistence
and crash recovery; it does not import FastAPI or Textual.

``runner`` is injected so the HTTP layer can pass ``tinvest.execution`` while
tests can pass a fake and the TUI can later pass the same in-process runner.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import inspect
import logging
import os
from pathlib import Path
import socket
import threading
import traceback
from typing import Any
from uuid import uuid4

from tinvest.common.cancel import CancelToken, RunCancelled, cancel_scope
from tinvest.common.paths import project_root
from tinvest.runs.metadata import GitInfo, read_git_info
from tinvest.runs.models import (
    ACTIVE_STATUSES,
    CANCELED,
    DONE,
    ERROR,
    LIVE_MODE,
    PREPARING_SAMPLE,
    QUEUED,
    Run,
    utc_now,
)
from tinvest.runs.store import RunStore

logger = logging.getLogger(__name__)

RunnerFn = Callable[..., dict[str, Any]]

#: Callback arguments a runner may simply not support. They are stripped from
#: the call when the runner's signature neither declares them nor accepts
#: ``**kwargs``, so third-party runners written before these hooks keep working.
_OPTIONAL_KWARGS = ("cancel", "on_artifact")


class RunService:
    """Single-flight runs with persistence, history and recovery.

    ``runners`` maps a run mode (``live``/``demo``) to its executor. The legacy
    ``runner=`` argument still works and is registered under ``mode``.
    """

    def __init__(
        self,
        store: RunStore,
        runner: RunnerFn | None = None,
        *,
        runners: Mapping[str, RunnerFn] | None = None,
        mode: str = LIVE_MODE,
        root: Path | None = None,
        git_reader: Callable[[Path], GitInfo] = read_git_info,
    ) -> None:
        if runner is not None and runners is not None:
            raise TypeError("Pass either runner= or runners=, not both")
        if runners is None:
            if runner is None:
                raise TypeError("RunService requires runner= or runners=")
            runners = {mode: runner}
        if not runners:
            raise ValueError("RunService needs at least one runner")
        self._store = store
        self._runners: dict[str, RunnerFn] = dict(runners)
        self._mode = mode
        self._root = Path(root) if root is not None else project_root()
        self._git_reader = git_reader
        # A stable owner id across container restarts: a fresh random hostname
        # would look like "another host" and block recovery of our own runs.
        self._host = os.getenv("TINVEST_OWNER_HOST", "").strip() or socket.gethostname()
        self._lock = threading.Lock()
        self._active_id: str | None = None
        self._cache: dict[str, Run] = {}
        self._tokens: dict[str, CancelToken] = {}
        self._cancelling: set[str] = set()

    @property
    def store(self) -> RunStore:
        """The backing store; the API uses it to pick an error policy."""
        return self._store

    def start(
        self,
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        mode: str | None = None,
    ) -> Run:
        selected = mode or self._mode
        if selected not in self._runners:
            raise ValueError(
                f"Run mode {selected!r} is not configured; available: "
                f"{', '.join(sorted(self._runners))}"
            )
        with self._lock:
            active = self._active()
            if active is not None:
                raise RuntimeError(f"Another experiment is already running: {active.id}")
            now = utc_now()
            git = self._git_reader(self._root)
            run = Run(
                id=str(uuid4()),
                experiment=experiment,
                status=QUEUED,
                created_at=now,
                updated_at=now,
                params=dict(params or {}),
                sample=dict(sample) if sample is not None else None,
                mode=selected,
                git_branch=git.branch,
                git_commit=git.commit,
                git_dirty=git.dirty,
                owner_host=self._host,
                owner_pid=os.getpid(),
            )
            # Persist before the thread starts: a crash after this point still
            # leaves a queued record that recovery can close out.
            self._store.save(run)
            self._cache[run.id] = run
            self._active_id = run.id
            cancel = CancelToken()
            self._tokens[run.id] = cancel

        thread = threading.Thread(
            target=self._execute,
            kwargs={
                "run_id": run.id,
                "experiment": experiment,
                "token": token,
                "params": run.params,
                "sample": run.sample,
                "cancel": cancel,
            },
            daemon=True,
            name=f"tinvest-run-{run.id[:8]}",
        )
        thread.start()
        return run

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            cached = self._cache.get(run_id)
            active_id = self._active_id
        # The in-memory copy is authoritative only for a run this service owns.
        # Other runs are re-read so a TUI and an API sharing a directory see
        # each other's updates.
        if cached is not None and run_id == active_id:
            return cached
        stored = self._store.get(run_id)
        if stored is None:
            return cached
        if cached is None or stored.updated_at >= cached.updated_at:
            with self._lock:
                self._cache[run_id] = stored
            return stored
        return cached

    def list(
        self,
        *,
        limit: int | None = 50,
        offset: int = 0,
        experiment: str | None = None,
        status: str | None = None,
    ) -> list[Run]:
        runs = self._all(
            experiment=experiment,
            status=status,
        )
        start = max(0, offset)
        if limit is None:
            return runs[start:]
        return runs[start : start + max(0, limit)]

    def count(self, *, experiment: str | None = None, status: str | None = None) -> int:
        return len(self._all(experiment=experiment, status=status))

    def active(self) -> Run | None:
        with self._lock:
            return self._active()

    def cancel(self, run_id: str) -> bool:
        """Ask the runner of ``run_id`` to stop at its next checkpoint.

        Returns ``False`` when the run is not the active one (already finished,
        unknown, or owned by another process). The thread is never killed.
        """
        with self._lock:
            if run_id != self._active_id:
                return False
            token = self._tokens.get(run_id)
            if token is None:
                return False
            token.cancel()
            self._cancelling.add(run_id)
            return True

    def is_cancelling(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._cancelling

    def recover(self) -> int:
        """Close runs left behind by a process that is no longer alive."""
        recovered = 0
        with self._lock:
            active_id = self._active_id
        for run in self._store.list(limit=None):
            if run.status not in ACTIVE_STATUSES or run.id == active_id:
                continue
            if self._owned_by_live_process(run):
                continue
            now = utc_now()
            run.status = ERROR
            run.error = "Run interrupted: the process that owned it is no longer running."
            run.finished_at = now
            run.updated_at = now
            self._store.save(run)
            with self._lock:
                self._cache[run.id] = run
            recovered += 1
        if recovered:
            logger.info("Recovered %s interrupted run(s)", recovered)
        return recovered

    def _all(self, *, experiment: str | None, status: str | None) -> list[Run]:
        # Disk is the source of truth; memory may be ahead for an active run.
        with self._lock:
            memory = dict(self._cache)
        persisted = {run.id: run for run in self._store.list(limit=None)}
        for run in memory.values():
            existing = persisted.get(run.id)
            if existing is None or run.updated_at >= existing.updated_at:
                persisted[run.id] = run
        runs = [
            run
            for run in persisted.values()
            if (experiment is None or run.experiment == experiment)
            and (status is None or run.status == status)
        ]
        runs.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        return runs

    def _active(self) -> Run | None:
        if self._active_id is None:
            return None
        return self._cache.get(self._active_id)

    def _execute(
        self,
        *,
        run_id: str,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        cancel: CancelToken,
    ) -> None:
        runner = self._runner_for(run_id)
        if runner is None:  # pragma: no cover - guarded by start()
            self._fail(run_id, RuntimeError("Runner disappeared"))
            return
        self._update(run_id, status=PREPARING_SAMPLE, started_at=utc_now())
        try:
            with cancel_scope(cancel):
                result = _invoke_runner(
                    runner,
                    experiment=experiment,
                    token=token,
                    params=params,
                    sample=sample,
                    cancel=cancel,
                    on_phase=lambda phase: self._set_status(run_id, phase),
                    on_artifact=lambda artifact: self._append_artifact(run_id, artifact),
                )
            self._finish(run_id, result)
        except RunCancelled:
            self._mark_canceled(run_id)
        except Exception as exc:  # noqa: BLE001 — surface any failure to the UI
            if cancel.cancelled:
                self._mark_canceled(run_id)
            else:
                self._fail(run_id, exc)
        finally:
            with self._lock:
                self._tokens.pop(run_id, None)
                self._cancelling.discard(run_id)
                if self._active_id == run_id:
                    self._active_id = None

    def _runner_for(self, run_id: str) -> RunnerFn | None:
        with self._lock:
            run = self._cache.get(run_id)
        if run is None:
            return None
        return self._runners.get(run.mode)

    def _set_status(self, run_id: str, status: str) -> None:
        with self._lock:
            run = self._cache.get(run_id)
            if run is None or run.status == status:
                return
            now = utc_now()
            run.status = status
            if run.started_at is None:
                run.started_at = now
            run.updated_at = now
            self._persist(run)

    def _update(self, run_id: str, **fields: Any) -> None:
        with self._lock:
            run = self._cache.get(run_id)
            if run is None:
                return
            for key, value in fields.items():
                if value is not None:
                    setattr(run, key, value)
            run.updated_at = utc_now()
            self._persist(run)

    def _append_artifact(self, run_id: str, artifact: dict[str, Any]) -> None:
        """Persist an artifact as soon as it exists, even if the run later fails.

        A publication happens before analytics, so a cancelled or crashed run
        already has data in ClickHouse; the history must say so instead of
        pretending nothing was written.
        """
        with self._lock:
            run = self._cache.get(run_id)
            if run is None:
                return
            run.artifacts = [*(run.artifacts or []), dict(artifact)]
            run.updated_at = utc_now()
            self._persist(run)

    def _finish(self, run_id: str, result: dict[str, Any]) -> None:
        with self._lock:
            run = self._cache.get(run_id)
            if run is None:
                return
            now = utc_now()
            run.status = DONE
            run.summary = result.get("summary")
            run.charts = list(result.get("charts") or [])
            run.message = result.get("message")
            run.error = None
            # A runner that reports artifacts in its result wins; otherwise the
            # ones streamed through on_artifact (already persisted) survive.
            reported = list(result.get("artifacts") or [])
            run.artifacts = reported or list(run.artifacts or [])
            meta = result.get("sample_meta")
            if isinstance(meta, dict):
                run.sample_meta = meta
                fingerprint = meta.get("fingerprint")
                run.sample_fingerprint = str(fingerprint) if fingerprint else None
            run.finished_at = now
            run.updated_at = now
            self._persist(run)

    def _mark_canceled(self, run_id: str) -> None:
        with self._lock:
            run = self._cache.get(run_id)
            if run is None:
                return
            now = utc_now()
            run.status = CANCELED
            run.message = "Отменено пользователем"
            run.error = None
            run.finished_at = now
            run.updated_at = now
            self._persist(run)

    def _fail(self, run_id: str, exc: Exception) -> None:
        with self._lock:
            run = self._cache.get(run_id)
            if run is None:
                return
            now = utc_now()
            run.status = ERROR
            run.error = f"{exc}\n{traceback.format_exc()}"
            run.finished_at = now
            run.updated_at = now
            self._persist(run)

    def _persist(self, run: Run) -> None:
        try:
            self._store.save(run)
        except Exception:  # noqa: BLE001 — keep the in-memory result usable
            logger.exception("Failed to persist run %s", run.id)

    def _owned_by_live_process(self, run: Run) -> bool:
        if run.owner_host not in (None, self._host):
            # A run owned by another host cannot be checked safely.
            return True
        if run.owner_pid is None:
            return False
        if run.owner_pid == os.getpid():
            return run.id == self._active_id
        return _pid_alive(run.owner_pid)


def _invoke_runner(runner: RunnerFn, **kwargs: Any) -> dict[str, Any]:
    """Call a runner, passing optional callbacks only when it accepts them.

    Keeps third-party runners written against the pre-cancel/pre-artifact
    signature working while our own runners get the token and the artifact
    callback.
    """
    try:
        parameters = inspect.signature(runner).parameters
    except (TypeError, ValueError):  # builtins and odd callables
        return runner(**kwargs)
    accepts_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    if not accepts_kwargs:
        for name in _OPTIONAL_KWARGS:
            if name not in parameters:
                kwargs.pop(name, None)
    return runner(**kwargs)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# Compatibility alias for callers that imported ``RunManager``.
RunManager = RunService
