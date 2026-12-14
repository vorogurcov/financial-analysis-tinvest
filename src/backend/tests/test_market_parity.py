"""A5 parity: the ClickHouse path computes exactly what the file path computed.

Both paths run the same domain functions (``clean_ohlcv``,
``_ticker_panel_rows``, ``equal_weight_market``), so the guarantee that matters
is that they receive the same candles. Path A is the legacy pipeline
(``write_candles`` + ``load_panel``); path B is ``MarketService._collect_panel``
reading frames "from ClickHouse" (an in-memory store that emulates the
``ReplacingMergeTree(fetched_at)`` upsert). The paths are compared on values,
dtypes, NaN positions, row order, the dropped-return journal and
``sample_content_id`` before and after a read-back normalization.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse.identity import (
    MARKET_COLUMNS,
    PANEL_COLUMNS,
    sample_content_id,
)
from tinvest.clickhouse.reader import _as_market, _as_panel
from tinvest.client.frames import CandleFrame
from tinvest.execution.model import SampleBundle, SampleKey
from tinvest.market import service as service_module
from tinvest.market.service import MarketService
from tinvest.research.panel import equal_weight_market, load_panel
from tinvest.research.universe import UniverseFrame, universe_path
from tinvest.storage import write_candles

TICKERS = ("AAA", "BBB", "JMP")
TODAY = date(2024, 6, 1)


def _candles(ticker: str, rows: int = 300, *, seed: int = 0) -> CandleFrame:
    times = pd.bdate_range("2020-01-02", periods=rows, tz="UTC")
    rng = np.random.default_rng(seed)
    close = 100.0 + np.arange(rows, dtype=float) * 0.1
    close = close * np.exp(np.cumsum(rng.normal(0.0, 0.002, rows)))
    if ticker == "JMP":
        # One +60% jump: _ticker_panel_rows must drop the same return in both
        # paths and write the same journal row.
        close[150:] *= 1.6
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


def _catalog(root=None) -> UniverseFrame:
    rows = []
    for ticker in TICKERS:
        rows.append(
            {
                "ticker": ticker,
                "figi": f"FIGI_{ticker}",
                "name": f"Name {ticker}",
                "class_code": "TQBR",
                "currency": "rub",
                "country_of_risk": "RU",
                "lot": 10,
                "sector": "energy",
                "share_type": "common",
                "issue_size": 1_000,
                "nominal": 1.0,
                "div_yield_flag": False,
                "liquidity_flag": True,
                "short_enabled_flag": True,
                "ipo_date": pd.Timestamp("2010-01-01", tz="UTC"),
                "included": True,
                "exclude_reason": "",
            }
        )
    frame = pd.DataFrame(rows)
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def _file_path(tmp_path) -> tuple[object, object, pd.DataFrame]:
    """Path A: the legacy file pipeline."""
    frames = {}
    for index, ticker in enumerate(TICKERS):
        frame = _candles(ticker, seed=index)
        frames[ticker] = frame
        write_candles(frame, tmp_path / "data" / "processed" / ticker)
    catalog = _catalog()
    path = universe_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    catalog.to_parquet(path, index=False)

    panel = load_panel(tmp_path, return_jump=0.5)
    market = equal_weight_market(panel)
    dropped = pd.read_csv(tmp_path / "data" / "processed" / "dropped_returns.csv")
    return panel, market, dropped


def _market_store_path(tmp_path, monkeypatch) -> tuple[object, object, pd.DataFrame]:
    """Path B: the same candles, "read back" from ClickHouse."""
    frames = {}
    for index, ticker in enumerate(TICKERS):
        # Emulate the ReplacingMergeTree(fetched_at) upsert: the last write of a
        # (ticker, time) key wins, exactly like ``drop_duplicates(keep="last")``.
        raw = pd.DataFrame(_candles(ticker, seed=index))
        raw = pd.concat([raw, raw.tail(2)], ignore_index=True)
        raw = raw.drop_duplicates(["time"], keep="last").reset_index(drop=True)
        frames[ticker] = CandleFrame.build(raw)

    monkeypatch.setattr(
        service_module,
        "read_candles_bulk",
        lambda client, tickers, *, class_code, start=None, end=None: {
            str(ticker): frames[str(ticker)] for ticker in tickers
        },
    )
    catalog = _catalog()
    service = MarketService(client_factory=lambda: object())
    panel, dropped = service._collect_panel(
        object(),
        catalog,
        return_jump=0.5,
        today=TODAY,
    )
    return panel, equal_weight_market(panel), dropped


def test_the_panel_is_identical_to_the_file_path(tmp_path, monkeypatch) -> None:
    file_panel, file_market, file_dropped = _file_path(tmp_path)
    store_panel, store_market, store_dropped = _market_store_path(tmp_path, monkeypatch)

    pd.testing.assert_frame_equal(
        pd.DataFrame(file_panel).reset_index(drop=True),
        pd.DataFrame(store_panel).reset_index(drop=True),
    )
    pd.testing.assert_frame_equal(
        pd.DataFrame(file_market).reset_index(drop=True),
        pd.DataFrame(store_market).reset_index(drop=True),
    )

    # The jump journal is identical: same ticker, same count, no other drops.
    assert len(file_dropped) == len(store_dropped) == 1
    assert str(file_dropped["ticker"].iloc[0]) == str(store_dropped["ticker"].iloc[0]) == "JMP"
    assert float(file_dropped["simple_return"].iloc[0]) == pytest.approx(
        float(store_dropped["simple_return"].iloc[0])
    )


def test_sample_id_survives_the_read_back_normalization(tmp_path, monkeypatch) -> None:
    _file_panel, _file_market, _dropped = _file_path(tmp_path)
    panel, market, _store_dropped = _market_store_path(tmp_path, monkeypatch)

    bundle = SampleBundle(
        key=SampleKey(
            as_of=TODAY,
            min_bars=252,
            return_jump=0.5,
            refresh=False,
            tickers=TICKERS,
            start=date(2020, 1, 1),
            end=date(2024, 6, 1),
        ),
        universe=_catalog(),
        panel=panel,
        market=market,
    )
    sample_id = sample_content_id(bundle)

    # Emulate publish + read_panel/read_market: NaN -> NULL -> NaN.
    raw_panel = pd.DataFrame(bundle.panel).loc[:, list(PANEL_COLUMNS)].copy()
    raw_panel["log_return"] = pd.Series(
        [
            float(value) if np.isfinite(value) else None
            for value in pd.to_numeric(raw_panel["log_return"]).to_numpy(dtype="float64")
        ],
        index=raw_panel.index,
        dtype=object,
    )
    raw_market = pd.DataFrame(bundle.market).loc[:, list(MARKET_COLUMNS)].copy()

    read_back = replace(
        bundle,
        panel=_as_panel(raw_panel),
        market=_as_market(raw_market),
    )
    assert sample_content_id(read_back) == sample_id
