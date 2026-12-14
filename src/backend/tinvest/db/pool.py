"""Lazy, process-local psycopg connection pooling.

The pool is created on the first database operation, never at import time, so
``tinvest-tui --demo`` and any file-store code path keep working with no DSN,
no server and no driver imports. ``psycopg`` is imported inside the methods for
the same reason: the file store must not pay for it.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from tinvest.db.config import normalize_dsn, redact_dsn

logger = logging.getLogger(__name__)

DEFAULT_MIN_SIZE = 1
DEFAULT_MAX_SIZE = 5
DEFAULT_TIMEOUT = 5.0


class LazyPool:
    """Open a ``psycopg_pool.ConnectionPool`` when it is first needed."""

    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = DEFAULT_MIN_SIZE,
        max_size: int = DEFAULT_MAX_SIZE,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        if not dsn.strip():
            raise ValueError("PostgreSQL DSN is empty")
        self._dsn = normalize_dsn(dsn)
        self._display_dsn = redact_dsn(self._dsn)
        self._min_size = min_size
        self._max_size = max_size
        self._timeout = timeout
        self._pool: Any | None = None
        self._lock = threading.Lock()

    @property
    def display_dsn(self) -> str:
        """DSN with the password masked; safe for logs and errors."""
        return self._display_dsn

    def _ensure_open(self) -> Any:
        if self._pool is not None:
            return self._pool
        with self._lock:
            if self._pool is not None:
                return self._pool
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            pool = ConnectionPool(
                conninfo=self._dsn,
                min_size=self._min_size,
                max_size=self._max_size,
                timeout=self._timeout,
                kwargs={"row_factory": dict_row},
                open=False,
                name="tinvest-runs",
            )
            try:
                pool.open(wait=True, timeout=self._timeout)
            except Exception:
                # Leave no half-open pool behind: the next operation retries.
                pool.close()
                raise
            self._pool = pool
            logger.info("Connected to PostgreSQL at %s", self._display_dsn)
            return pool

    @contextmanager
    def connection(self) -> Iterator[Any]:
        """Check out a dict-row connection and return it to the pool."""
        pool = self._ensure_open()
        with pool.connection() as conn:
            yield conn

    def close(self) -> None:
        """Close the pool; a later operation opens a new one."""
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()

    def __enter__(self) -> "LazyPool":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
