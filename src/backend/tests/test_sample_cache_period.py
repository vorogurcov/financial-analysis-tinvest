"""SampleCache separates periods and sample_meta carries the requested period."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd

from tinvest.execution.model import SampleBundle, SampleKey, sample_meta
from tinvest.execution.sample import SampleCache
from tinvest.research.panel import MarketFrame, PanelFrame
from tinvest.research.universe import UniverseFrame


def _bundle(key: SampleKey) -> SampleBundle:
    return SampleBundle(
        key=key,
        universe=UniverseFrame.blank(),
        panel=PanelFrame.blank(),
        market=MarketFrame.blank(),
    )


class FakeService:
    def __init__(self) -> None:
        self.keys: list[SampleKey] = []

    def build_sample(self, token: str, key: SampleKey) -> SampleBundle:
        del token
        self.keys.append(key)
        return _bundle(key)


def _key(start: date, end: date) -> SampleKey:
    return SampleKey(
        as_of=date(2024, 1, 1),
        min_bars=252,
        return_jump=0.5,
        refresh=False,
        tickers=("AAA",),
        start=start,
        end=end,
    )


def test_different_periods_are_different_cache_entries() -> None:
    service = FakeService()
    cache = SampleCache(service=service)
    first = cache.get_or_build("t", _key(date(2024, 1, 1), date(2024, 2, 1)))
    second = cache.get_or_build("t", _key(date(2024, 1, 1), date(2024, 3, 1)))
    again = cache.get_or_build("t", _key(date(2024, 1, 1), date(2024, 2, 1)))
    assert first is again
    assert second is not first
    assert len(service.keys) == 2


def test_sample_meta_has_requested_period_and_survives_minimal_double() -> None:
    key = _key(date(2024, 1, 1), date(2024, 2, 1))
    panel = pd.DataFrame(
        {
            "ticker": ["A", "A"],
            "time": pd.to_datetime(["2024-01-02", "2024-01-03"], utc=True),
        }
    )
    meta = sample_meta(SimpleNamespace(key=key, panel=panel))
    assert meta["period"] == {"start": "2024-01-01", "end": "2024-02-01"}
    assert meta["n_tickers"] == 1
    minimal = sample_meta(SimpleNamespace(panel=panel))
    assert minimal["n_rows"] == 2
    assert minimal["period"] is None
