"""Leaf value objects of one research sample: the key, the bundle, the meta.

This module exists to break an import cycle. The working path is

``execution.sample`` → ``market.service`` → ``clickhouse.publish`` →
``execution.model``

and not back into ``execution.sample``: ``publish`` imports only this leaf
module, so a partially initialized cache module can never be read. The module
therefore depends on ``pandas`` and the standard library at runtime; frame types
appear under ``TYPE_CHECKING`` only.

``SampleKey.as_of`` is required on purpose: it is the Moscow trading date of the
build, and every caller passes ``moscow_today()`` explicitly. A hidden clock
inside a value object would make cache tests depend on the wall clock, and the
date must be read once per build so the catalog and the panel share one cutoff.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
import hashlib
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from tinvest.research.panel import MarketFrame, PanelFrame
    from tinvest.research.universe import UniverseFrame


@dataclass(frozen=True)
class SampleKey:
    """Everything that changes the sample content, including the portfolio.

    ``as_of`` makes the daily rollover a legitimate cache miss: a long-lived
    process must top up the candle tail once per trading day, and the date is
    part of the identity instead of a hidden argument. ``refresh`` is not
    content: after a refresh the bundle is cached under the same key with
    ``refresh=False``.
    """

    as_of: date
    min_bars: int
    return_jump: float
    refresh: bool
    tickers: tuple[str, ...]
    start: date
    end: date


@dataclass
class SampleBundle:
    """The frames one build produced, plus the ClickHouse identity it got.

    ``sample_id`` and ``artifacts`` default to ``None`` because demo bundles and
    test doubles have neither; the live service always fills them.
    """

    key: SampleKey
    universe: UniverseFrame
    panel: PanelFrame
    market: MarketFrame
    sample_id: str | None = None
    artifacts: list[dict[str, Any]] | None = field(default=None)


def sample_meta(bundle: SampleBundle) -> dict[str, Any]:
    """Describe the sample that was actually used for the run.

    The fingerprint is a structural identity (tickers, date range, row count)
    rather than a hash of every return. It is cheap, stable across processes
    and good enough to warn when two runs were made on different samples.
    """
    panel = pd.DataFrame(bundle.panel)
    tickers = sorted(str(value) for value in panel["ticker"].unique())
    times = pd.to_datetime(panel["time"], utc=True, errors="coerce")
    start = times.min()
    end = times.max()
    digest = hashlib.sha256()
    digest.update("\n".join(tickers).encode("utf-8"))
    digest.update(
        f"|{start.isoformat() if pd.notna(start) else ''}"
        f"|{end.isoformat() if pd.notna(end) else ''}"
        f"|{len(panel)}".encode("utf-8")
    )
    key = getattr(bundle, "key", None)
    period: dict[str, str] | None = None
    if key is not None and hasattr(key, "start") and hasattr(key, "end"):
        period = {"start": key.start.isoformat(), "end": key.end.isoformat()}
    return {
        "fingerprint": f"sha256:{digest.hexdigest()[:16]}",
        "n_tickers": len(tickers),
        "n_rows": int(len(panel)),
        "start": start.isoformat() if pd.notna(start) else None,
        "end": end.isoformat() if pd.notna(end) else None,
        "period": period,
    }


__all__ = ["SampleBundle", "SampleKey", "sample_meta"]
