"""Application service for experiment runs.

The service is the shared entry point for the HTTP API today and for the TUI
and a future MCP adapter tomorrow. It owns FIFO queueing, persistence and crash
recovery; it does not import FastAPI or Textual.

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
from tinvest.common.paths import launch_results_root, project_root
from tinvest.execution.figures import results_dir_for
from tinvest.execution.period import resolve_period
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
_OPTIONAL_KWARGS = ("cancel", "on_artifact", "results_dir")


class RunService:
    """Queued runs with persistence, history and recovery.

    Runs are executed one at a time: ``enqueue`` persists a ``queued`` record
    and ``advance`` starts the oldest one when the slot is free. ``start`` is
    the backwards-compatible one-shot (enqueue + advance).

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
        token_provider: Callable[[], str] | None = None,
        results_root: Path | None = None,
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
        # Fixed when injected (tests); otherwise resolved lazily so .env loaded
        # by create_app/build_service is respected even for the API module-level
        # service instance.
        self._results_root: Path | None = (
            Path(results_root) if results_root is not None else None
        )
        self._git_reader = git_reader
        # A queued run that survived a restart has lost its in-memory token, so
        # the queue asks this provider instead of persisting a secret to disk.
        self._token_provider: Callable[[], str] = token_provider or (
            lambda: os.getenv("TINVEST_TOKEN", "")
        )
        # A stable owner id across container restarts: a fresh random hostname
        # would look like "another host" and block recovery of our own runs.
        self._host = os.getenv("TINVEST_OWNER_HOST", "").strip() or socket.gethostname()
        self._lock = threading.Lock()
        self._active_id: str | None = None
        self._cache: dict[str, Run] = {}
        self._tokens: dict[str, CancelToken] = {}
        self._pending_tokens: dict[str, str] = {}
        self._cancelling: set[str] = set()

    @property
    def store(self) -> RunStore:
        """The backing store; the API uses it to pick an error policy."""
        return self._store

    @property
    def results_root(self) -> Path:
        """Configured or lazily resolved root of saved real charts."""
        if self._results_root is None:
            self._results_root = launch_results_root()
        return self._results_root

    def start(
        self,
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        mode: str | None = None,
        chat_id: str | None = None,
        save_charts: bool = True,
        session_name: str | None = None,
    ) -> Run:
        """Create a run and let the queue start it when a slot is free."""
        run = self.enqueue(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            mode=mode,
            chat_id=chat_id,
            save_charts=save_charts,
            session_name=session_name,
        )
        self.advance()
        return run

    def enqueue(
        self,
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        mode: str | None = None,
        chat_id: str | None = None,
        save_charts: bool = True,
        session_name: str | None = None,
    ) -> Run:
        """Persist a ``queued`` run without starting anything.

        The token stays in memory: it must not end up in ``run.json``. A queue
        that survives a restart falls back to ``token_provider`` on advance.
        """
        selected = mode or self._mode
        if selected not in self._runners:
            raise ValueError(
                f"Run mode {selected!r} is not configured; available: "
                f"{', '.join(sorted(self._runners))}"
            )
        sample_payload: dict[str, Any] | None = None
        if sample is not None:
            # Single normalization point for TUI, API and future MCP: concrete
            # dates are persisted so a queued run is reproducible after restart.
            sample_payload = dict(sample)
            start, end = resolve_period(sample_payload)
            sample_payload["start_date"] = start.isoformat()
            sample_payload["end_date"] = end.isoformat()
        clean_session_name = (
            str(session_name).strip() if session_name is not None else ""
        ) or None
        with self._lock:
            now = utc_now()
            git = self._git_reader(self._root)
            run = Run(
                id=str(uuid4()),
                experiment=experiment,
                status=QUEUED,
                created_at=now,
                updated_at=now,
                params=dict(params or {}),
                sample=sample_payload,
                mode=selected,
                chat_id=chat_id,
                git_branch=git.branch,
                git_commit=git.commit,
                git_dirty=git.dirty,
                owner_host=self._host,
                owner_pid=os.getpid(),
                save_charts=bool(save_charts),
                session_name=clean_session_name,
            )
            # Persist before any thread starts: a crash after this point still
            # leaves a queued record that recovery and the next advance resume.
            self._store.save(run)
            self._cache[run.id] = run
            self._pending_tokens[run.id] = token
        return run

    def advance(self) -> Run | None:
        """Start the oldest queued run when nothing is executing."""
        while True:
            with self._lock:
                if self._active_id is not None:
                    return None
                queued = self._all_unlocked(status=QUEUED)
                queued.sort(key=lambda item: (item.created_at, item.id))
                if not queued:
                    return None
                run = queued[0]
                pending = self._pending_tokens.pop(run.id, None)
                if pending is not None:
                    token = pending
                else:
                    # The run outlived its process: ask the provider. ``None``
                    # here means "no token at all", unlike an explicit "".
                    token = self._provided_token() or None
                if run.mode == LIVE_MODE and token is None:
                    # A queued live run that outlived its process has no token;
                    # report it instead of crashing the worker thread.
                    self._fail_queued_locked(
                        run,
                        "TINVEST_TOKEN не задан: прогон из очереди не может быть запущен. "
                        "Задайте токен и запустите /run снова.",
                    )
                    continue
                if token is None:
                    token = ""
                cancel = CancelToken()
                self._tokens[run.id] = cancel
                self._active_id = run.id
                # Taking a queued run may mean taking it over from a dead
                # process; the owner must point at the executing process.
                run.owner_host = self._host
                run.owner_pid = os.getpid()
                run.updated_at = utc_now()
                self._cache[run.id] = run
                self._persist(run)
            thread = threading.Thread(
                target=self._execute,
                kwargs={
                    "run_id": run.id,
                    "experiment": run.experiment,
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

    def queued(self) -> list[Run]:
        """All waiting runs in FIFO order (``created_at``, then id)."""
        with self._lock:
            runs = self._all_unlocked(status=QUEUED)
        runs.sort(key=lambda item: (item.created_at, item.id))
        return runs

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
        """Cancel an active run or drop a queued one before it starts.

        Returns ``False`` when the run is unknown, already finished, or owned by
        another process. The active thread is never killed.
        """
        with self._lock:
            if run_id == self._active_id:
                token = self._tokens.get(run_id)
                if token is None:
                    return False
                token.cancel()
                self._cancelling.add(run_id)
                return True
            run = self._cache.get(run_id) or self._store.get(run_id)
            if run is None or run.status != QUEUED:
                return False
            now = utc_now()
            run.status = CANCELED
            run.message = "Отменено до запуска"
            run.error = None
            run.finished_at = now
            run.updated_at = now
            self._persist(run)
            self._cache[run.id] = run
            self._pending_tokens.pop(run.id, None)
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
            # A queued run belongs to the queue, not to a dead execution: it is
            # resumed by a later ``advance()`` after recovery.
            if run.status == QUEUED:
                continue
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
        with self._lock:
            runs = self._all_unlocked(experiment=experiment, status=status)
        runs.sort(key=lambda item: (item.created_at, item.id), reverse=True)
        return runs

    def _all_unlocked(self, *, experiment: str | None = None, status: str | None = None) -> list[Run]:
        """Merge disk and memory; the caller holds ``self._lock``."""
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
        with self._lock:
            run = self._cache.get(run_id)
        results_dir: Path | None = None
        if run is not None and run.save_charts:
            results_dir = results_dir_for(run, self.results_root)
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
                    results_dir=results_dir,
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
            # Start the next queued run outside the lock: ``advance`` takes it
            # again, and re-entering a non-reentrant lock would deadlock. A
            # crash here must not kill the finishing worker.
            try:
                self.advance()
            except Exception:
                logger.exception("Failed to advance the run queue")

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

    def _provided_token(self) -> str:
        try:
            return str(self._token_provider() or "")
        except Exception:  # noqa: BLE001 — a broken provider must not stop the queue
            logger.exception("Token provider failed")
            return ""

    def _fail_queued_locked(self, run: Run, message: str) -> None:
        """Terminate a queued run the service cannot execute; caller holds the lock."""
        now = utc_now()
        run.status = ERROR
        run.error = message
        run.finished_at = now
        run.updated_at = now
        self._persist(run)
        self._cache[run.id] = run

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
