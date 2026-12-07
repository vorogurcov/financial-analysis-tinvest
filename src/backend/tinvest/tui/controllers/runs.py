"""Run lifecycle on top of ``RunService``: start, poll, cancel, resolve ids."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tinvest.runs.models import TERMINAL_STATUSES, Run
from tinvest.runs.service import RunService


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
    """Owns the active run id and polling state; delegates execution to the service."""

    def __init__(
        self,
        service: RunService,
        *,
        on_update: Callable[[Run], None] | None = None,
        on_finish: Callable[[Run], None] | None = None,
    ) -> None:
        self.service = service
        self.active_id: str | None = None
        self.last_id: str | None = None
        self.cancel_requested = False
        self._on_update = on_update
        self._on_finish = on_finish

    @property
    def is_active(self) -> bool:
        return self.active_id is not None

    def start(
        self,
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        mode: str | None = None,
    ) -> Run:
        if self.active_id is not None:
            raise RuntimeError("Дождитесь завершения активного прогона.")
        run = self.service.start(
            experiment=experiment,
            token=token,
            params=params,
            sample=sample,
            mode=mode,
        )
        self.active_id = run.id
        self.last_id = run.id
        self.cancel_requested = False
        return run

    def poll(self) -> Run | None:
        """Read the active run; call hooks and clear state on a terminal status."""
        if self.active_id is None:
            return None
        run = self.service.get(self.active_id)
        if run is None:
            return None
        if self._on_update is not None:
            self._on_update(run)
        if run.status in TERMINAL_STATUSES:
            self.active_id = None
            self.last_id = run.id
            self.cancel_requested = False
            if self._on_finish is not None:
                self._on_finish(run)
        return run

    def cancel(self) -> bool:
        if self.active_id is None:
            return False
        canceled = self.service.cancel(self.active_id)
        if canceled:
            self.cancel_requested = True
        return canceled

    def active(self) -> Run | None:
        if self.active_id is None:
            return None
        return self.service.get(self.active_id)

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
