"""Market-data orchestration: ClickHouse is the single source of truth.

Import the module you need, not the package:

* :mod:`tinvest.market.ingest` — incremental candle collection per ticker;
* :mod:`tinvest.market.service` — the one writer of the catalog and the sample
  snapshot (``MarketService.build_sample``).

The package deliberately re-exports nothing. ``execution.sample`` imports
``market.service`` at module import time, so anything imported here would become
part of that cycle and could reintroduce the partially initialized module the
leaf :mod:`tinvest.execution.model` was created to avoid.
"""
