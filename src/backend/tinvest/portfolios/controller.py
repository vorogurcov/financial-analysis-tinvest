"""Portfolio CRUD rules, independent of the TUI and of the chat model.

The controller owns the invariants — the default is protected, a portfolio is
never empty, names are unique and may not shadow a ``/portfolio`` subcommand —
and the store owns the bytes. Callers (the TUI today, an HTTP layer later) pass
plain values in and get plain values out.
"""

from __future__ import annotations

from collections.abc import Iterable
import logging
from typing import Any
from uuid import uuid4

from tinvest.portfolios.models import (
    DEFAULT_PORTFOLIO_ID,
    MAX_PORTFOLIO_TICKERS,
    Portfolio,
    is_reserved_name,
    materialize as _materialize,
    normalize_tickers,
    validate_name,
    validate_tickers,
)
from tinvest.portfolios.store import PortfolioStore
from tinvest.runs.models import utc_now

logger = logging.getLogger(__name__)

EMPTY_PORTFOLIO_MESSAGE = "Портфель не может быть пустым"


class PortfolioController:
    """CRUD over a ``PortfolioStore`` with an invalidated read cache."""

    def __init__(self, store: PortfolioStore) -> None:
        self.store = store
        self._cache: list[Portfolio] | None = None

    # ------------------------------------------------------------------
    # reads

    def ensure_default(self) -> Portfolio:
        portfolio = self.store.ensure_default()
        self._cache = None
        return portfolio

    def list(self) -> list[Portfolio]:
        if self._cache is None:
            self._cache = self.store.list()
        return list(self._cache)

    def get(self, portfolio_id: str | None) -> Portfolio | None:
        if not portfolio_id:
            return None
        for portfolio in self.list():
            if portfolio.id == portfolio_id:
                return portfolio
        return self.store.load(portfolio_id)

    def find(self, text: str) -> Portfolio | None:
        """Resolve a name (case-insensitive) or an id."""
        needle = (text or "").strip()
        if not needle:
            return None
        lowered = needle.lower()
        for portfolio in self.list():
            if portfolio.name.lower() == lowered:
                return portfolio
        for portfolio in self.list():
            if portfolio.id == needle:
                return portfolio
        return None

    def active(self, portfolio_id: str | None) -> Portfolio:
        """The portfolio a chat runs on; a missing id self-heals to default."""
        if portfolio_id:
            loaded = self.store.load(portfolio_id)
            if loaded is not None:
                return loaded
        return self.ensure_default()

    def materialize(self, portfolio: Portfolio) -> dict[str, Any]:
        return _materialize(portfolio)

    # ------------------------------------------------------------------
    # writes

    def create(self, name: str | None, tickers: Iterable[str]) -> Portfolio:
        """Create a portfolio; an empty name becomes ``portfolio-N``."""
        resolved = (name or "").strip()
        if resolved:
            resolved = validate_name(resolved)
            self._reject_reserved(resolved)
            self._reject_taken(resolved)
        else:
            resolved = self._next_name()
        normalized = normalize_tickers(tickers)
        validate_tickers(normalized)
        now = utc_now()
        portfolio = Portfolio(
            id=str(uuid4()),
            name=resolved,
            tickers=normalized,
            created_at=now,
            updated_at=now,
        )
        self.store.save(portfolio)
        self._cache = None
        return portfolio

    def rename(self, portfolio_id: str, name: str) -> bool:
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        portfolio = self.get(portfolio_id)
        if portfolio is None:
            return False
        cleaned = validate_name(name)
        self._reject_reserved(cleaned)
        self._reject_taken(cleaned, except_id=portfolio.id)
        updated = self._replaced(portfolio, name=cleaned)
        return self._save(updated)

    def set_tickers(self, portfolio_id: str, tickers: Iterable[str]) -> bool:
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        portfolio = self.get(portfolio_id)
        if portfolio is None:
            return False
        normalized = normalize_tickers(tickers)
        validate_tickers(normalized)
        return self._save(self._replaced(portfolio, tickers=normalized))

    def update(
        self,
        portfolio_id: str,
        *,
        name: str,
        tickers: Iterable[str],
    ) -> bool:
        """Rename and re-compose in one write.

        Both values are validated before the first byte is written, so a bad
        ticker can never leave a half-applied rename behind.
        """
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        portfolio = self.get(portfolio_id)
        if portfolio is None:
            return False
        cleaned = validate_name(name)
        self._reject_reserved(cleaned)
        self._reject_taken(cleaned, except_id=portfolio.id)
        normalized = normalize_tickers(tickers)
        validate_tickers(normalized)
        return self._save(self._replaced(portfolio, name=cleaned, tickers=normalized))

    def add(self, portfolio_id: str, tickers: Iterable[str]) -> bool:
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        portfolio = self.get(portfolio_id)
        if portfolio is None:
            return False
        extra = normalize_tickers(tickers)
        if not extra:
            return False
        combined = normalize_tickers(portfolio.tickers + extra)
        if len(combined) > MAX_PORTFOLIO_TICKERS:
            raise ValueError(f"В портфеле не больше {MAX_PORTFOLIO_TICKERS} тикеров")
        return self._save(self._replaced(portfolio, tickers=combined))

    def remove(self, portfolio_id: str, tickers: Iterable[str]) -> bool:
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        portfolio = self.get(portfolio_id)
        if portfolio is None:
            return False
        drop = set(normalize_tickers(tickers))
        if not drop:
            return False
        remaining = tuple(ticker for ticker in portfolio.tickers if ticker not in drop)
        if not remaining:
            raise ValueError(EMPTY_PORTFOLIO_MESSAGE)
        if remaining == portfolio.tickers:
            return False
        return self._save(self._replaced(portfolio, tickers=remaining))

    def delete(self, portfolio_id: str, *, active_id: str | None) -> bool:
        """Delete a portfolio; the default and the open one are protected."""
        if portfolio_id == DEFAULT_PORTFOLIO_ID:
            return False
        if active_id is not None and portfolio_id == active_id:
            return False
        deleted = self.store.delete(portfolio_id)
        if deleted:
            self._cache = None
        return deleted

    # ------------------------------------------------------------------
    # helpers

    def _replaced(
        self,
        portfolio: Portfolio,
        *,
        name: str | None = None,
        tickers: tuple[str, ...] | None = None,
    ) -> Portfolio:
        return Portfolio(
            id=portfolio.id,
            name=portfolio.name if name is None else name,
            tickers=portfolio.tickers if tickers is None else tickers,
            created_at=portfolio.created_at,
            updated_at=utc_now(),
        )

    def _save(self, portfolio: Portfolio) -> bool:
        try:
            self.store.save(portfolio)
        except OSError:
            logger.warning("Could not persist portfolio %s", portfolio.id, exc_info=True)
            return False
        self._cache = None
        return True

    def _reject_reserved(self, name: str) -> None:
        if is_reserved_name(name):
            raise ValueError(
                f"Имя «{name}» совпадает с подкомандой /portfolio; выберите другое"
            )

    def _reject_taken(self, name: str, *, except_id: str | None = None) -> None:
        lowered = name.lower()
        for portfolio in self.list():
            if portfolio.id == except_id:
                continue
            if portfolio.name.lower() == lowered:
                raise ValueError(f"Портфель с именем «{portfolio.name}» уже существует")

    def _next_name(self) -> str:
        existing = {portfolio.name.lower() for portfolio in self.list()}
        index = 1
        while f"portfolio-{index}".lower() in existing:
            index += 1
        return f"portfolio-{index}"
