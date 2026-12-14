"""Run lifecycle on top of ``RunService``: enqueue, watch, poll, cancel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tinvest.runs.models import QUEUED, Run
from tinvest.runs.service import RunService


@dataclass(frozen=True)
class ChatRunState:
    """What the sessions screen shows for one chat."""

    active: Run | None = None
    queued: int = 0


def resolve_short_id(runs: list[Run], value: str) -> tuple[Run | None, str | None]:
    """Resolve a full id or a unique prefix.

    Returns ``(run, error)``; exactly one of them is set. A prefix that matches
    several runs is an error rather than an arbitrary choice.
    """
    cleaned = value.strip()
    if not cleaned:
        return None, "Укажите id прогона."
    exact = [run for run in runs if run.id == cleaned]
    if len(exact) == 1:
        return exact[0], None
    matches = [run for run in runs if run.id.startswith(cleaned)]
    if not matches:
        return None, f"Прогон {cleaned} не найден."
    if len(matches) > 1:
        preview = ", ".join(run.id[:8] for run in matches[:5])
        return None, f"Неоднозначный id {cleaned}: {preview}… Введите больше символов."
    return matches[0], None


class RunController:
    """Watch many runs while the service executes them one at a time.

    The feed may switch chats while a run continues in the background, so the
    controller tracks every non-terminal run it has seen rather than a single
    ``active_id``.
    """

    def __init__(
        self,
        service: RunService,
        *,
        on_update: Callable[[Run], None] | None = None,
        on_finish: Callable[[Run], None] | None = None,
    ) -> None:
        self.service = service
        self.last_id: str | None = None
        self._watched: dict[str, tuple[str, Any]] = {}
        self._watched_runs: dict[str, Run] = {}
        self._cancel_requested: set[str] = set()
        self._on_update = on_update
        self._on_finish = on_finish

    # ------------------------------------------------------------------
    # state

    @property
    def is_active(self) -> bool:
        return self.service.active() is not None

    @property
    def active_id(self) -> str | None:
        active = self.service.active()
        return active.id if active is not None else None

    @property
    def cancel_requested(self) -> bool:
        """True when at least one watched run has a pending cancellation."""
        return bool(self._cancel_requested)

    @property
    def cancel_requested_ids(self) -> set[str]:
        return set(self._cancel_requested)

    # ------------------------------------------------------------------
    # queue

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
        """Persist a queued run, watch it and start it if the slot is free."""
        run = self.service.enqueue(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            mode=mode,
            chat_id=chat_id,
            save_charts=save_charts,
            session_name=session_name,
        )
        self.last_id = run.id
        self.watch(run)
        self.service.advance()
        return run

    # Compatibility with the pre-queue call sites.
    def start(self, **kwargs: Any) -> Run:
        return self.enqueue(**kwargs)

    def watch(self, run: Run) -> None:
        """Track a non-terminal run so ``poll`` reports its progress."""
        if run.is_terminal:
            return
        self.last_id = run.id
        self._watched[run.id] = (run.status, run.updated_at)
        self._watched_runs[run.id] = run

    def poll(self) -> list[Run]:
        """Read watched runs; fire hooks only when status or timestamp moved."""
        changed: list[Run] = []
        for run_id in list(self._watched):
            run = self.service.get(run_id)
            if run is None:
                self._watched.pop(run_id, None)
                self._watched_runs.pop(run_id, None)
                continue
            self._watched_runs[run_id] = run
            signature = (run.status, run.updated_at)
            if signature != self._watched[run_id]:
                self._watched[run_id] = signature
                if self._on_update is not None:
                    self._on_update(run)
            changed.append(run)
            if run.is_terminal:
                self._watched.pop(run_id, None)
                self._watched_runs.pop(run_id, None)
                self._cancel_requested.discard(run_id)
                if self._on_finish is not None:
                    self._on_finish(run)
        return changed

    def cancel(self, run_id: str) -> bool:
        """Cancel an active or queued run; remember a cooperative request."""
        before = self.service.get(run_id)
        was_queued = before is not None and before.status == QUEUED
        if not self.service.cancel(run_id):
            return False
        run = self.service.get(run_id) or before
        if was_queued or (run is not None and run.status == QUEUED):
            # The service cancels a queued run immediately; there is no
            # "cancelling" phase and the card must switch to canceled at once.
            self._cancel_requested.discard(run_id)
            self._watched.pop(run_id, None)
            self._watched_runs.pop(run_id, None)
            if run is not None and self._on_update is not None:
                self._on_update(run)
        else:
            self._cancel_requested.add(run_id)
        return True

    # ------------------------------------------------------------------
    # queries

    def active(self) -> Run | None:
        return self.service.active()

    def queued(self) -> list[Run]:
        return self.service.queued()

    def active_for(self, chat_id: str | None) -> Run | None:
        active = self.service.active()
        if active is None or chat_id is None or active.chat_id != chat_id:
            return None
        return active

    def queued_for(self, chat_id: str | None) -> list[Run]:
        # Status-line polling uses the watched snapshot, not a full store read
        # every 0.3 s; every run enqueued by this controller is watched and
        # every run in an opened chat is watched by ``_rebuild_transcript``.
        if chat_id is None:
            return []
        runs = [
            run
            for run in self._watched_runs.values()
            if run.status == QUEUED and run.chat_id == chat_id
        ]
        runs.sort(key=lambda item: (item.created_at, item.id))
        return runs

    def last(self) -> Run | None:
        if self.last_id is None:
            return None
        return self.service.get(self.last_id)

    def get(self, run_id: str) -> Run | None:
        return self.service.get(run_id)

    def history(
        self,
        *,
        limit: int = 100,
        experiment: str | None = None,
        status: str | None = None,
    ) -> list[Run]:
        return self.service.list(limit=limit, experiment=experiment, status=status)

    def find(self, value: str) -> tuple[Run | None, str | None]:
        return resolve_short_id(self.service.list(limit=None), value)
