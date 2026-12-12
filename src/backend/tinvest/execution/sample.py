"""In-memory research sample cache keyed by ResearchConfig fields.

When a run changes its portfolio the sample identity changes, so the cache is
keyed on the portfolio tickers as well: two chats running different portfolios
must not share a bundle.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import logging
import threading

from tinvest.common.paths import project_root
from tinvest.research.config import ResearchConfig
from tinvest.research.panel import MarketFrame, PanelFrame, equal_weight_market, load_panel
from tinvest.research.universe import UniverseFrame, build_universe

logger = logging.getLogger(__name__)

#: How many distinct samples stay in memory before the oldest is evicted.
SAMPLE_CACHE_SIZE = 3


@dataclass(frozen=True)
class SampleKey:
    """Everything that changes the sample content, including the portfolio."""

    lookback_days: int
    min_bars: int
    return_jump: float
    refresh: bool
    tickers: tuple[str, ...]


@dataclass
class SampleBundle:
    key: SampleKey
    universe: UniverseFrame
    panel: PanelFrame
    market: MarketFrame


class SampleCache:
    """Build universe/panel once and reuse until sample parameters change."""

    def __init__(self, max_entries: int = SAMPLE_CACHE_SIZE) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, max_entries)
        self._bundles: OrderedDict[SampleKey, SampleBundle] = OrderedDict()

    def get_or_build(self, token: str, key: SampleKey) -> SampleBundle:
        with self._lock:
            if not key.refresh:
                cached = self._bundles.get(key)
                if cached is not None:
                    self._bundles.move_to_end(key)
                    logger.info("Reusing cached research sample")
                    return cached

            root = project_root()
            config = ResearchConfig(
                lookback_days=key.lookback_days,
                min_bars=key.min_bars,
                return_jump=key.return_jump,
                refresh=key.refresh,
                tickers=key.tickers,
            )
            logger.info(
                "Building research sample lookback=%s min_bars=%s n_tickers=%s refresh=%s",
                key.lookback_days,
                key.min_bars,
                len(key.tickers),
                key.refresh,
            )
            universe = build_universe(token, config, root=root)
            # Hand the freshly built catalog to the panel: ``universe.parquet``
            # on disk may describe another composition (P1-5 / P0-2).
            panel = load_panel(root, return_jump=key.return_jump, universe=universe)
            market = equal_weight_market(panel)
            # Cache with refresh=False so a later identical request reuses candles.
            cached_key = SampleKey(
                lookback_days=key.lookback_days,
                min_bars=key.min_bars,
                return_jump=key.return_jump,
                refresh=False,
                tickers=key.tickers,
            )
            bundle = SampleBundle(
                key=cached_key,
                universe=universe,
                panel=panel,
                market=market,
            )
            self._bundles[cached_key] = bundle
            self._bundles.move_to_end(cached_key)
            while len(self._bundles) > self._max_entries:
                self._bundles.popitem(last=False)
            return bundle


sample_cache = SampleCache()
