"""Configuration for the multi-instrument research pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from dotenv import load_dotenv

from tinvest.common.paths import default_output_dir, project_root
from tinvest.portfolios.models import (
    DEFAULT_PORTFOLIO_TICKERS,
    normalize_tickers,
    validate_tickers,
)


@dataclass(frozen=True)
class ResearchConfig:
    """Window and portfolio for the research universe and panel.

    ``tickers`` is mandatory and non-empty: the sample is always exactly the
    requested portfolio, there is no "whole market" mode any more.
    """

    lookback_days: int = 1095
    min_bars: int = 252
    return_jump: float = 0.5
    refresh: bool = False
    tickers: tuple[str, ...] = DEFAULT_PORTFOLIO_TICKERS
    output: Path = field(default_factory=default_output_dir)
    compare_ticker: str | None = None

    def __post_init__(self) -> None:
        if self.lookback_days < 1:
            raise ValueError("lookback_days must be at least 1")
        if self.min_bars < 2:
            raise ValueError("min_bars must be at least 2")
        if self.return_jump <= 0:
            raise ValueError("return_jump must be positive")
        tickers = normalize_tickers(self.tickers)
        validate_tickers(tickers)
        object.__setattr__(self, "tickers", tickers)
        object.__setattr__(self, "output", Path(self.output))
        raw_ticker = self.compare_ticker.strip().upper() if isinstance(self.compare_ticker, str) else ""
        object.__setattr__(self, "compare_ticker", raw_ticker or None)


def load_research_settings(env_path: Path | None = None) -> ResearchConfig:
    """Read research overrides from ``.env`` at the project root."""
    root = project_root()
    path = env_path if env_path is not None else root / ".env"
    if path.is_file():
        load_dotenv(path)
    lookback = int(os.getenv("TINVEST_RESEARCH_LOOKBACK_DAYS", "1095") or "1095")
    compare_ticker = os.getenv("TINVEST_RESEARCH_COMPARE_TICKER", "")
    return ResearchConfig(
        lookback_days=lookback,
        compare_ticker=compare_ticker,
    )
