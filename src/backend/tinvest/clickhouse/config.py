"""Environment configuration for the ClickHouse market-data store.

ClickHouse is the single source of truth for market data in the live path, so
"disabled" no longer means "publish is a no-op": a live build fails with a
readable message and ``/api/tickers`` answers ``503``. Demo runs and unit tests
keep working without a server, which is why the settings are still read lazily.

The contract mirrors :mod:`tinvest.db.config`: variables are read on every call,
so a test or a CLI can change them after import, and ``src/backend/.env`` is
consulted only when the process environment stays silent. This module never
connects to a server and never imports the driver.

Variables (all optional):

``TINVEST_CLICKHOUSE_HOST``
    Empty or missing disables the store: the live path refuses to run and the
    API reports the catalog as unavailable (``503``), never as an empty list.
``TINVEST_CLICKHOUSE_PORT``
    HTTP interface port, ``8123`` by default.
``TINVEST_CLICKHOUSE_USER`` / ``TINVEST_CLICKHOUSE_PASSWORD``
    Credentials. The password never reaches ``repr`` or log lines.
``TINVEST_CLICKHOUSE_DB``
    Database name, ``tinvest`` by default; must be an identifier.
``TINVEST_CLICKHOUSE_SECURE``
    ``1`` switches the client to HTTPS.
``TINVEST_CLICKHOUSE_REQUIRED``
    **Legacy, ignored.** It used to turn a publication failure into a run
    error. ClickHouse is now the only source of truth for market data, so an
    error is fatal by definition and the flag is parsed only to keep old
    ``.env`` files valid.
``TINVEST_CLICKHOUSE_CONNECT_TIMEOUT`` / ``TINVEST_CLICKHOUSE_READ_TIMEOUT``
    Seconds, ``5`` and ``30`` by default.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Final

from dotenv import load_dotenv

from tinvest.common.paths import project_root

HOST_ENV: Final = "TINVEST_CLICKHOUSE_HOST"
PORT_ENV: Final = "TINVEST_CLICKHOUSE_PORT"
USER_ENV: Final = "TINVEST_CLICKHOUSE_USER"
PASSWORD_ENV: Final = "TINVEST_CLICKHOUSE_PASSWORD"
DATABASE_ENV: Final = "TINVEST_CLICKHOUSE_DB"
SECURE_ENV: Final = "TINVEST_CLICKHOUSE_SECURE"
REQUIRED_ENV: Final = "TINVEST_CLICKHOUSE_REQUIRED"
CONNECT_TIMEOUT_ENV: Final = "TINVEST_CLICKHOUSE_CONNECT_TIMEOUT"
READ_TIMEOUT_ENV: Final = "TINVEST_CLICKHOUSE_READ_TIMEOUT"

DEFAULT_PORT: Final = 8123
DEFAULT_USER: Final = "default"
DEFAULT_DATABASE: Final = "tinvest"
DEFAULT_CONNECT_TIMEOUT: Final = 5.0
DEFAULT_READ_TIMEOUT: Final = 30.0

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})
_DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class ClickHouseSettings:
    host: str
    port: int = 8123
    user: str = "default"
    password: str = field(default="", repr=False)
    database: str = "tinvest"
    secure: bool = False
    required: bool = False
    connect_timeout: float = 5.0
    send_receive_timeout: float = 30.0

    def __repr__(self) -> str:
        return (
            f"ClickHouseSettings(host={self.host!r}, port={self.port}, "
            f"user={self.user!r}, password=***, database={self.database!r}, "
            f"secure={self.secure}, required={self.required})"
        )

    @property
    def endpoint(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def describe(self) -> str:
        """One log-safe line: endpoint, database and user, never the password."""
        return f"{self.endpoint}/{self.database} as {self.user}"


def _load_project_env() -> None:
    """Read ``src/backend/.env`` only when the process environment is silent."""
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def _parse_bool(name: str) -> bool:
    raw = _env(name)
    if not raw:
        return False
    lowered = raw.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ValueError(
        f"{name}={raw!r} is not a boolean; use one of: 0, 1, true, false, yes, no, on, off"
    )


def _parse_port() -> int:
    raw = _env(PORT_ENV)
    if not raw:
        return DEFAULT_PORT
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{PORT_ENV}={raw!r} is not an integer port") from None
    if value <= 0 or value > 65535:
        raise ValueError(f"{PORT_ENV}={value} is outside the port range 1..65535")
    return value


def _parse_timeout(name: str, default: float) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r} is not a number of seconds") from None
    if value <= 0:
        raise ValueError(f"{name}={value} must be greater than zero")
    return value


def _parse_database() -> str:
    raw = _env(DATABASE_ENV)
    if not raw:
        return DEFAULT_DATABASE
    if not _DATABASE_NAME.match(raw):
        raise ValueError(
            f"{DATABASE_ENV}={raw!r} is not a valid database name "
            "(expected ^[A-Za-z_][A-Za-z0-9_]*$)"
        )
    return raw


def clickhouse_settings() -> ClickHouseSettings | None:
    """Return the configured settings, or None when the store is disabled."""
    host = _env(HOST_ENV)
    if not host:
        # Matches db.config: the project .env is only a fallback, and a
        # developer's local file must not switch the store on by accident.
        _load_project_env()
        host = _env(HOST_ENV)
    if not host:
        return None
    return ClickHouseSettings(
        host=host,
        port=_parse_port(),
        user=_env(USER_ENV) or DEFAULT_USER,
        password=os.getenv(PASSWORD_ENV, ""),
        database=_parse_database(),
        secure=_parse_bool(SECURE_ENV),
        required=_parse_bool(REQUIRED_ENV),
        connect_timeout=_parse_timeout(CONNECT_TIMEOUT_ENV, DEFAULT_CONNECT_TIMEOUT),
        send_receive_timeout=_parse_timeout(READ_TIMEOUT_ENV, DEFAULT_READ_TIMEOUT),
    )
