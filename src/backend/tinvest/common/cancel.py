"""Cooperative cancellation primitives shared by every layer.

They live in ``common`` so ``runs`` can import them without pulling matplotlib
and the analytics package into a TUI started with ``--demo``. The current token
is kept in a ``contextvars.ContextVar`` so deep helpers can call
``check_cancel()`` without threading a parameter through every private
signature; outside a run the check is a no-op.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import threading


class RunCancelled(Exception):
    """The user asked to stop this run."""


@dataclass
class CancelToken:
    """Thread-safe cancel flag shared between the UI thread and a run."""

    _event: threading.Event = field(default_factory=threading.Event)

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise RunCancelled("Отменено пользователем")


_TOKEN: ContextVar[CancelToken | None] = ContextVar("tinvest_cancel_token", default=None)


def check_cancel() -> None:
    """Raise ``RunCancelled`` when the current run has been cancelled."""
    token = _TOKEN.get()
    if token is not None:
        token.check()


@contextmanager
def cancel_scope(token: CancelToken | None) -> Iterator[CancelToken | None]:
    """Install ``token`` as the current cancellation source."""
    reset = _TOKEN.set(token)
    try:
        yield token
    finally:
        _TOKEN.reset(reset)


def current_token() -> CancelToken | None:
    return _TOKEN.get()
