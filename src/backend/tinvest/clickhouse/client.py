"""Lazy ClickHouse client with a bootstrap ``CREATE DATABASE`` step.

``clickhouse_connect`` is imported inside :func:`_connect`, so importing this
module (and every module that imports it) works on a machine without the
driver. The first real connection creates the database over a throwaway
connection that has no ``database`` selected: ``get_client(database=...)``
fails with ``UNKNOWN_DATABASE`` when the database does not exist yet.

The client is cached per process only when it comes from the environment.
Explicit settings (tests, CLI overrides) always get a fresh client and are never
cached, so one caller cannot poison another.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from tinvest.clickhouse.config import HOST_ENV, ClickHouseSettings, clickhouse_settings
from tinvest.clickhouse.errors import ClickHouseDisabled, ClickHouseUnavailable

logger = logging.getLogger(__name__)

_client: Any | None = None
_lock = threading.Lock()


def is_enabled() -> bool:
    """Whether ``TINVEST_CLICKHOUSE_HOST`` configures a store."""
    return clickhouse_settings() is not None


def get_client(settings: ClickHouseSettings | None = None) -> Any:
    """Return a ClickHouse client, creating the database on first use.

    ``settings=None`` uses the environment and caches one client per process.
    Explicit settings (tests, CLI overrides) are never cached.
    """
    resolved = settings if settings is not None else clickhouse_settings()
    if resolved is None:
        raise ClickHouseDisabled(f"{HOST_ENV} is empty; the ClickHouse store is disabled")
    if settings is not None:
        return _bootstrap(resolved)

    global _client
    with _lock:
        if _client is None:
            _client = _bootstrap(resolved)
        return _client


def reset_client() -> None:
    """Close and forget the cached client; the next call reconnects.

    Called by the publisher after ``ClickHouseUnavailable`` so the following run
    does not inherit a dead connection.
    """
    global _client
    with _lock:
        client, _client = _client, None
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001 — closing a dead client is best effort
            logger.debug("Ignoring an error while closing the ClickHouse client", exc_info=True)


def ping(settings: ClickHouseSettings | None = None) -> bool:
    """``SELECT 1`` — used by the CLI and by manual smoke checks."""
    try:
        client = get_client(settings)
        client.command("SELECT 1")
    except Exception:  # noqa: BLE001 — a health check reports, it does not raise
        logger.debug("ClickHouse ping failed", exc_info=True)
        return False
    return True


def _bootstrap(settings: ClickHouseSettings) -> Any:
    """Create the database if needed, then connect to it.

    Order matters: a working client cannot be built before the database exists,
    and the bootstrap connection must be closed before the real one is opened.
    """
    bootstrap = _connect(settings, database="")
    try:
        bootstrap.command(f"CREATE DATABASE IF NOT EXISTS `{settings.database}`")
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseUnavailable(
            f"ClickHouse is unreachable at {settings.endpoint}: {exc}"
        ) from exc
    finally:
        try:
            bootstrap.close()
        except Exception:  # noqa: BLE001 — the real error is already on its way
            logger.debug("Ignoring an error while closing the bootstrap client", exc_info=True)
    return _connect(settings, database=settings.database)


def _connect(settings: ClickHouseSettings, *, database: str) -> Any:
    try:
        import clickhouse_connect

        return clickhouse_connect.get_client(
            host=settings.host,
            port=settings.port,
            username=settings.user,
            password=settings.password,
            database=database,
            secure=settings.secure,
            connect_timeout=int(settings.connect_timeout),
            send_receive_timeout=int(settings.send_receive_timeout),
        )
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseUnavailable(
            f"ClickHouse is unreachable at {settings.endpoint}: {exc}"
        ) from exc


__all__ = [
    "get_client",
    "is_enabled",
    "ping",
    "reset_client",
]
