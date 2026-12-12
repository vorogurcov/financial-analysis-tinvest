"""File-backed portfolio store: one JSON file per portfolio.

The layout mirrors ``ChatStore``: ``<state_dir>/portfolios/<id>.json`` next to
``chats/`` and ``tui.json``. Atomic writes and a per-file format mean a corrupt
portfolio is skipped with a warning instead of poisoning the whole list.
"""

from __future__ import annotations

import logging
from pathlib import Path

from tinvest.common.jsonio import atomic_write_json, read_json
from tinvest.portfolios.models import (
    DEFAULT_PORTFOLIO_ID,
    DEFAULT_PORTFOLIO_NAME,
    DEFAULT_PORTFOLIO_TICKERS,
    Portfolio,
    default_portfolio,
    normalize_tickers,
)
from tinvest.runs.models import parse_dt, utc_now

logger = logging.getLogger(__name__)


class PortfolioStore:
    """Persistence for portfolios; creates the directory on construction."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            # A read-only state dir must not stop the app: the default portfolio
            # still exists in memory and every write is reported on the log line.
            logger.warning("Portfolio directory is not writable: %s", self.root, exc_info=True)

    def _path(self, portfolio_id: str) -> Path:
        safe = "".join(char for char in portfolio_id if char.isalnum() or char in "-_")
        return self.root / f"{safe}.json"

    def ensure_default(self) -> Portfolio:
        """Return the canonical default, healing a missing or altered file.

        The business rule is "the default is exactly these 15 tickers": a file
        whose id, name or composition differs is overwritten rather than
        trusted. A read-only state dir keeps the canonical value in memory.
        """
        path = self._path(DEFAULT_PORTFOLIO_ID)
        existing = read_json(path)
        current = self._canonical(existing)
        if current is not None:
            return current

        # Keep the original creation stamp when the file is merely altered: the
        # rewrite then looks like a repair, not like a brand-new portfolio.
        created_at = (
            parse_dt(existing.get("created_at")) if isinstance(existing, dict) else None
        )
        canon = default_portfolio()
        if created_at is not None:
            canon = Portfolio(
                id=canon.id,
                name=canon.name,
                tickers=canon.tickers,
                created_at=created_at,
                updated_at=utc_now(),
            )
        try:
            self.save(canon)
        except OSError:
            logger.warning(
                "Default portfolio is not writable; using the in-memory canonical value",
                extra={"path": str(path)},
                exc_info=True,
            )
        return canon

    def default_is_intact(self) -> bool:
        """True when ``default.json`` already holds the canonical portfolio."""
        return self._canonical(read_json(self._path(DEFAULT_PORTFOLIO_ID))) is not None

    def _canonical(self, payload: object) -> Portfolio | None:
        """Return the parsed default when the file already holds the canon."""
        if not isinstance(payload, dict):
            return None
        try:
            portfolio = Portfolio.from_dict(payload)
        except (KeyError, TypeError, ValueError):
            return None
        if portfolio.id != DEFAULT_PORTFOLIO_ID:
            return None
        if portfolio.name != DEFAULT_PORTFOLIO_NAME:
            return None
        if portfolio.tickers != normalize_tickers(DEFAULT_PORTFOLIO_TICKERS):
            return None
        return portfolio

    def list(self) -> list[Portfolio]:
        """Default first, then the rest by most recently updated."""
        portfolios: list[Portfolio] = []
        try:
            paths = sorted(self.root.glob("*.json"))
        except OSError:
            logger.warning("Could not list portfolios in %s", self.root, exc_info=True)
            return []
        for path in paths:
            portfolio = self._read(path)
            if portfolio is not None:
                portfolios.append(portfolio)
        portfolios.sort(key=lambda item: item.updated_at, reverse=True)
        portfolios.sort(key=lambda item: not item.is_default)
        return portfolios

    def load(self, portfolio_id: str) -> Portfolio | None:
        return self._read(self._path(portfolio_id))

    def save(self, portfolio: Portfolio) -> None:
        atomic_write_json(self._path(portfolio.id), portfolio.to_dict())

    def delete(self, portfolio_id: str) -> bool:
        path = self._path(portfolio_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            logger.warning("Could not delete portfolio file %s", path, exc_info=True)
            return False
        return True

    def find_by_name(self, name: str) -> Portfolio | None:
        needle = name.strip().lower()
        if not needle:
            return None
        for portfolio in self.list():
            if portfolio.name.lower() == needle:
                return portfolio
        return None

    def _read(self, path: Path) -> Portfolio | None:
        payload = read_json(path)
        if not isinstance(payload, dict):
            if path.exists():
                logger.warning("Skipping unreadable portfolio file: %s", path)
            return None
        try:
            return Portfolio.from_dict(payload)
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("Skipping corrupt portfolio file %s: %s", path, exc)
            return None
