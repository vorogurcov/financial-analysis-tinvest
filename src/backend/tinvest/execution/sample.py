"""In-memory research sample cache keyed by ``SampleKey``.

When a run changes its portfolio the sample identity changes, so the cache is
keyed on the portfolio tickers as well: two chats running different portfolios
must not share a bundle. The trading date (``SampleKey.as_of``) is part of the
key too, so the daily rollover of a long-lived process is a legitimate cache
miss and the candle tail is topped up once per day.

The build itself runs **outside** the lock. The lock protects only the dict: the
network and ClickHouse are not the cache, and two portfolios must not serialize
behind one download. Two concurrent builds of the same key are allowed and
harmless: the content is identical, ``sample_id`` collapses in
``ReplacingMergeTree`` and the second publisher sees ``is_published``.

``SampleKey``, ``SampleBundle`` and ``sample_meta`` live in the leaf
:mod:`tinvest.execution.model` and are re-exported here, so existing imports
(``tinvest.execution.sample``) keep working while the import cycle
``sample → market.service → clickhouse.publish → sample`` is broken.
"""

from __future__ import annotations

from collections import OrderedDict
import dataclasses
import logging
import threading

from tinvest.execution.model import SampleBundle, SampleKey, sample_meta
from tinvest.market.service import MarketService, market_service

logger = logging.getLogger(__name__)

#: How many distinct samples stay in memory before the oldest is evicted.
SAMPLE_CACHE_SIZE = 3


class SampleCache:
    """Build a sample once and reuse it until its key changes."""

    def __init__(
        self,
        max_entries: int = SAMPLE_CACHE_SIZE,
        *,
        service: MarketService | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, max_entries)
        self._bundles: OrderedDict[SampleKey, SampleBundle] = OrderedDict()
        # Injected in tests; the module-level service in production.
        self._service = service if service is not None else market_service

    def get_or_build(self, token: str, key: SampleKey) -> SampleBundle:
        with self._lock:
            if not key.refresh:
                cached = self._bundles.get(key)
                if cached is not None:
                    self._bundles.move_to_end(key)
                    logger.info("Reusing cached research sample")
                    return cached

        logger.info(
            "Building research sample as_of=%s start=%s end=%s min_bars=%s n_tickers=%s refresh=%s",
            key.as_of,
            key.start,
            key.end,
            key.min_bars,
            len(key.tickers),
            key.refresh,
        )
        bundle = self._service.build_sample(token, key)

        # Cache under refresh=False so a later identical request reuses the
        # bundle. The key is part of the bundle, so it is rewritten too: a
        # cached bundle never claims to be a refresh.
        cached_key = dataclasses.replace(key, refresh=False)
        bundle.key = cached_key
        with self._lock:
            self._bundles[cached_key] = bundle
            self._bundles.move_to_end(cached_key)
            while len(self._bundles) > self._max_entries:
                self._bundles.popitem(last=False)
        return bundle


sample_cache = SampleCache()

__all__ = [
    "SAMPLE_CACHE_SIZE",
    "SampleBundle",
    "SampleCache",
    "SampleKey",
    "market_service",
    "sample_cache",
    "sample_meta",
]
