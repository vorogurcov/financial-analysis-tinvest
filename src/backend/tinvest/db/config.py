"""Configuration for the optional PostgreSQL backend.

Environment contract (also documented in ``.env.example``):

``TINVEST_RUN_STORE``
    ``auto`` (default), ``file`` or ``postgres``.
``TINVEST_DATABASE_URL``
    libpq DSN. The primary spelling.
``TINVEST_DB_DSN``
    Legacy fallback for the same value.

Nothing here connects to a database: this module only reads environment
variables, so importing it stays free of network and driver side effects.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Final

from dotenv import load_dotenv

from tinvest.common.paths import project_root

RUN_STORE_ENV: Final = "TINVEST_RUN_STORE"
DATABASE_URL_ENV: Final = "TINVEST_DATABASE_URL"
DATABASE_DSN_ENV: Final = "TINVEST_DB_DSN"

STORE_KINDS: Final = ("auto", "file", "postgres")
DEFAULT_STORE_KIND: Final = "auto"

_DSN_PREFIX = re.compile(r"^postgresql\+[a-z0-9_]+://", re.IGNORECASE)
_URL_PASSWORD = re.compile(r"(://[^/:@]+):[^@]*@")


def _load_project_env() -> None:
    """Read ``src/backend/.env`` when the process environment is silent.

    Mirrors :func:`tinvest.runs.store.runs_dir`: container/user environment
    always wins because ``load_dotenv`` does not override existing variables.
    """
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)


def store_kind() -> str:
    """Requested run-store kind: ``auto``, ``file`` or ``postgres``."""
    raw = os.getenv(RUN_STORE_ENV, "").strip().lower()
    if not raw:
        _load_project_env()
        raw = os.getenv(RUN_STORE_ENV, "").strip().lower()
    if not raw:
        return DEFAULT_STORE_KIND
    if raw not in STORE_KINDS:
        allowed = ", ".join(STORE_KINDS)
        raise ValueError(f"Unknown {RUN_STORE_ENV}={raw!r}; expected one of: {allowed}")
    return raw


def database_url(explicit: str | None = None) -> str | None:
    """Resolve the PostgreSQL DSN, preferring ``TINVEST_DATABASE_URL``.

    Returns ``None`` when neither the argument nor the environment provides
    one, which lets ``auto`` fall back to the file store without side effects.
    """
    if explicit is not None:
        return normalize_dsn(explicit)
    for name in (DATABASE_URL_ENV, DATABASE_DSN_ENV):
        raw = os.getenv(name, "").strip()
        if raw:
            return normalize_dsn(raw)
    _load_project_env()
    for name in (DATABASE_URL_ENV, DATABASE_DSN_ENV):
        raw = os.getenv(name, "").strip()
        if raw:
            return normalize_dsn(raw)
    return None


def normalize_dsn(dsn: str) -> str:
    """Turn SQLAlchemy-style URLs into plain libpq DSNs.

    ``postgresql+psycopg://...`` is a common copy-paste from SQLAlchemy
    projects; psycopg itself only understands ``postgresql://...``.
    """
    cleaned = dsn.strip()
    return _DSN_PREFIX.sub("postgresql://", cleaned, count=1)


def redact_dsn(dsn: str) -> str:
    """Hide the password before a DSN reaches a log line or an exception."""
    return _URL_PASSWORD.sub(r"\1:***@", dsn)


def project_env_path() -> Path:
    """Path of the local ``.env``; exposed for tests and diagnostics."""
    return project_root() / ".env"
