"""MarketService period wiring: ingest/read bounds, panel clipping, today bar."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from t_tech.invest import ShareType

from tinvest.client.frames import CandleFrame
from tinvest.execution.model import SampleKey
from tinvest.execution.period import period_bounds
from tinvest.market import service as service_module
from tinvest.market.service import MarketService
from tinvest.research.panel import MarketFrame, PanelFrame
from tinvest.research.universe import UniverseFrame

TODAY = date(2024, 6, 1)
START = date(2024, 3, 1)
END = TODAY


def _candles(rows: int = 120, *, start: str = "2024-01-02", seed: int = 0) -> CandleFrame:
    times = pd.bdate_range(start=start, periods=rows, tz="UTC")
    close = 100.0 + np.arange(rows, dtype=float) * (0.1 + 0.01 * seed)
    return CandleFrame.build(
        pd.DataFrame(
            {
                "time": times,
                "open": close,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": np.full(rows, 1000, dtype="int64"),
            }
        )
    )


def _share(ticker: str) -> SimpleNamespace:
    return SimpleNamespace(
        ticker=ticker,
        figi=f"FIGI_{ticker}",
        name=f"Name {ticker}",
        class_code="TQBR",
        currency="rub",
        country_of_risk="RU",
        lot=10,
        sector="energy",
        share_type=ShareType.SHARE_TYPE_COMMON,
        issue_size=1_000,
        nominal=SimpleNamespace(units=1, nano=0),
        div_yield_flag=False,
        liquidity_flag=True,
        short_enabled_flag=True,
        ipo_date=pd.Timestamp("2010-01-01", tz="UTC").to_pydatetime(),
        otc_flag=False,
        blocked_tca_flag=False,
        for_qual_investor_flag=False,
        api_trade_available_flag=True,
        buy_available_flag=True,
        sell_available_flag=True,
    )


class FakeApi:
    def __init__(self, shares):
        self.instruments = SimpleNamespace(
            shares=lambda instrument_status: SimpleNamespace(instruments=list(shares))
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class Store:
    def __init__(self) -> None:
        self.ingest_calls: list[dict[str, Any]] = []
        self.read_calls: list[dict[str, Any]] = []
        self.frames = {"AAA": _candles(seed=0), "BBB": _candles(seed=1)}
        self.catalog = None
        self.panel = None
        self.market = None

    def ensure_schema(self, client):
        return []

    def ingest(self, client, token, **kwargs):
        self.ingest_calls.append(dict(kwargs))
        return SimpleNamespace(
            ticker=kwargs["ticker"],
            mode="topup",
            n_fetched=1,
            n_total=10,
            window_start=None,
            window_end=None,
            error=None,
        )

    def read_bulk(self, client, tickers, *, class_code, start=None, end=None):
        self.read_calls.append(
            {"tickers": list(tickers), "class_code": class_code, "start": start, "end": end}
        )
        result = {}
        for ticker in tickers:
            frame = pd.DataFrame(self.frames[str(ticker)])
            times = pd.to_datetime(frame["time"], utc=True)
            if start is not None:
                frame = frame.loc[times >= start]
                times = times.loc[frame.index]
            if end is not None:
                frame = frame.loc[times <= end]
            result[str(ticker)] = CandleFrame.build(frame.reset_index(drop=True))
        return result

    def publish_catalog(self, client, catalog, **kwargs):
        self.catalog = catalog
        return [{"kind": "clickhouse", "table": "universe_catalog", "rows": len(catalog)}]

    def read_catalog(self, client, *, catalog_id=None):
        return self.catalog

    def write_dropped(self, client, sample_id, dropped):
        return len(dropped)

    def publish_sample(self, bundle, **kwargs):
        self.panel = bundle.panel
        self.market = bundle.market
        return [{"kind": "clickhouse", "table": "panel_daily", "rows": len(bundle.panel)}]

    def is_published(self, sample_id, *, client):
        return False

    def count_rows(self, *, sample_id, client):
        return {"panel": len(self.panel or []), "market": len(self.market or []), "sample_publications": 1}

    def read_panel(self, *, sample_id, client):
        return self.panel

    def read_market(self, *, sample_id, client):
        return self.market

    def reset_client(self):
        return None


@pytest.fixture()
def store(monkeypatch):
    state = Store()
    for name, attr in (
        ("ensure_schema", "ensure_schema"),
        ("ingest_ticker", "ingest"),
        ("read_candles_bulk", "read_bulk"),
        ("publish_catalog", "publish_catalog"),
        ("read_catalog", "read_catalog"),
        ("write_dropped_returns", "write_dropped"),
        ("publish_sample", "publish_sample"),
        ("is_published", "is_published"),
        ("count_rows", "count_rows"),
        ("read_panel", "read_panel"),
        ("read_market", "read_market"),
        ("reset_client", "reset_client"),
    ):
        monkeypatch.setattr(service_module, name, getattr(state, attr))
    monkeypatch.setattr(service_module, "Client", lambda token: FakeApi([_share("AAA"), _share("BBB")]))
    monkeypatch.setattr(service_module, "moscow_today", lambda: TODAY)
    monkeypatch.setattr(service_module, "clickhouse_settings", lambda: SimpleNamespace(host="localhost"))
    return state


def _key(**kwargs) -> SampleKey:
    params = {
        "as_of": TODAY,
        "min_bars": 20,
        "return_jump": 0.5,
        "refresh": False,
        "tickers": ("AAA", "BBB"),
        "start": START,
        "end": END,
    }
    params.update(kwargs)
    return SampleKey(**params)


def test_ingest_and_both_reads_receive_period_bounds(store: Store) -> None:
    bundle = MarketService(client_factory=lambda: object()).build_sample("token", _key())
    lo, hi = period_bounds(START, END)
    assert all(call["start"] == START and call["end"] == END for call in store.ingest_calls)
    assert len(store.ingest_calls) == 2
    assert len(store.read_calls) == 2
    assert all(call["start"] == lo and call["end"] == hi for call in store.read_calls)
    times = pd.to_datetime(pd.DataFrame(bundle.panel)["time"], utc=True)
    assert not bundle.panel.empty
    assert (times >= lo).all() and (times <= hi).all()


def test_todays_bar_is_dropped_when_end_is_today(store: Store) -> None:
    today_frame = pd.DataFrame(
        {
            "time": [pd.Timestamp("2024-06-01T00:00:00Z")],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.5],
            "volume": [1000],
        }
    )
    base = pd.DataFrame(store.frames["AAA"])
    store.frames["AAA"] = CandleFrame.build(pd.concat([base, today_frame], ignore_index=True))
    bundle = MarketService(client_factory=lambda: object()).build_sample("token", _key())
    panel = pd.DataFrame(bundle.panel)
    times = pd.to_datetime(panel["time"], utc=True)
    local_dates = times.dt.tz_convert("Europe/Moscow").dt.date
    assert (local_dates != TODAY).all()
    assert times.max() < period_bounds(END, END)[1]
    assert isinstance(bundle.panel, PanelFrame)
    assert isinstance(bundle.market, MarketFrame)


def test_min_bars_is_counted_inside_the_window(store: Store) -> None:
    # In the selected March-May window AAA/BBB have ~65 bars; min_bars=100
    # excludes them even though their whole stored history has ~120 bars.
    bundle = MarketService(client_factory=lambda: object()).build_sample(
        "token", _key(min_bars=100)
    )
    assert bundle.panel.empty
    universe = pd.DataFrame(bundle.universe)
    assert set(universe["exclude_reason"]) == {"too_few_bars"}
