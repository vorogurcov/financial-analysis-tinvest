"""Portfolio domain: the value object, the canonical default and its rules.

A portfolio is a named, ordered tuple of tickers. It is the unit that replaces
the old "whole market" research sample: a run always executes on exactly one
portfolio, and the default one is the 15-ticker core that the product starts
with.

This module must not import Textual, the chat store or the runner: the API, the
TUI and the research pipeline all read the same rules, and the domain has to
stay importable from any of them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any, Final

from tinvest.runs.models import iso, parse_dt, utc_now

DEFAULT_PORTFOLIO_ID: Final = "default"
DEFAULT_PORTFOLIO_NAME: Final = "default"

#: The canonical composition. Exactly 15 names, order matters for presentation.
DEFAULT_PORTFOLIO_TICKERS: Final = (
    "SBER",
    "LKOH",
    "GAZP",
    "VTBR",
    "T",
    "YDEX",
    "X5",
    "ROSN",
    "NVTK",
    "GMKN",
    "PLZL",
    "TATN",
    "MOEX",
    "CHMF",
    "MTSS",
)

#: Upper bound, synchronized with the former ``max_names.max``.
MAX_PORTFOLIO_TICKERS: Final = 500
MAX_PORTFOLIO_NAME: Final = 64

#: Names that would shadow a ``/portfolio`` subcommand. Forbidden on create/rename.
RESERVED_PORTFOLIO_NAMES: Final = (
    "show",
    "use",
    "new",
    "edit",
    "rename",
    "add",
    "remove",
)

_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,15}$")


def normalize_tickers(raw: Iterable[str] | str) -> tuple[str, ...]:
    """``strip`` → ``upper`` → drop empty → de-duplicate, keeping order.

    A plain string is split on commas and whitespace: the TUI form and an
    API payload both arrive as free text, and a bare ``"SBER"`` must not turn
    into four one-letter tickers.
    """
    if isinstance(raw, str):
        items: Iterable[Any] = raw.replace(",", " ").split()
    else:
        items = raw
    seen: set[str] = set()
    tickers: list[str] = []
    for item in items:
        if item is None:
            continue
        text = str(item).strip().upper()
        if not text or text in seen:
            continue
        seen.add(text)
        tickers.append(text)
    return tuple(tickers)


def validate_tickers(tickers: tuple[str, ...]) -> None:
    """Reject an empty portfolio, an oversized one, or a malformed ticker."""
    if not tickers:
        raise ValueError("Портфель не может быть пустым")
    if len(tickers) > MAX_PORTFOLIO_TICKERS:
        raise ValueError(f"В портфеле не больше {MAX_PORTFOLIO_TICKERS} тикеров")
    invalid = [ticker for ticker in tickers if not _TICKER_RE.match(ticker)]
    if invalid:
        raise ValueError(f"Неверный формат тикера: {', '.join(invalid[:5])}")


def validate_name(name: str | None) -> str:
    """Return the trimmed name or raise: names are non-empty and ≤ 64 chars."""
    cleaned = name.strip() if isinstance(name, str) else ""
    if not cleaned:
        raise ValueError("Имя портфеля не может быть пустым")
    if len(cleaned) > MAX_PORTFOLIO_NAME:
        raise ValueError(f"Имя портфеля длиннее {MAX_PORTFOLIO_NAME} символов")
    return cleaned


def is_reserved_name(name: str) -> bool:
    return name.strip().lower() in RESERVED_PORTFOLIO_NAMES


@dataclass(frozen=True)
class Portfolio:
    """One named set of tickers."""

    id: str
    name: str
    tickers: tuple[str, ...]
    created_at: datetime
    updated_at: datetime

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_PORTFOLIO_ID

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "id": self.id,
            "name": self.name,
            "tickers": list(self.tickers),
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Portfolio":
        """Parse and normalize; raises ``ValueError`` for a corrupt document."""
        if not isinstance(data, Mapping):
            raise ValueError("Портфель должен быть JSON-объектом")
        portfolio_id = str(data.get("id") or "").strip()
        if not portfolio_id:
            raise ValueError("У портфеля отсутствует id")
        name = validate_name(data.get("name"))
        tickers = normalize_tickers(data.get("tickers") or ())
        validate_tickers(tickers)
        created_at = parse_dt(data.get("created_at")) or utc_now()
        updated_at = parse_dt(data.get("updated_at")) or created_at
        return cls(
            id=portfolio_id,
            name=name,
            tickers=tickers,
            created_at=created_at,
            updated_at=updated_at,
        )


def default_portfolio() -> Portfolio:
    now = utc_now()
    return Portfolio(
        id=DEFAULT_PORTFOLIO_ID,
        name=DEFAULT_PORTFOLIO_NAME,
        tickers=DEFAULT_PORTFOLIO_TICKERS,
        created_at=now,
        updated_at=now,
    )


def materialize(portfolio: Portfolio) -> dict[str, Any]:
    """Snapshot for ``sample["portfolio"]``; execution knows nothing else."""
    return {
        "id": portfolio.id,
        "name": portfolio.name,
        "tickers": list(portfolio.tickers),
    }


def portfolio_from_sample(sample: Mapping[str, Any] | None) -> dict[str, Any]:
    """Resolve the materialized portfolio inside a sample.

    A missing key keeps old chats, the HTTP API and ``research __main__``
    working on the default. A present but broken value is an error: the caller
    that produced it must be fixed, not silently downgraded to the default.
    """
    raw = sample.get("portfolio") if isinstance(sample, Mapping) else None
    if raw is None:
        return materialize(default_portfolio())
    if not isinstance(raw, Mapping):
        raise ValueError("portfolio в sample должен быть объектом")
    tickers = normalize_tickers(raw.get("tickers") or ())
    validate_tickers(tickers)
    portfolio_id = str(raw.get("id") or "").strip() or "custom"
    name = str(raw.get("name") or "").strip() or "custom"
    return {"id": portfolio_id, "name": name, "tickers": list(tickers)}
