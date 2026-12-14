"""SQL layer of layer-1 daily candles: raw OHLCV per ticker and board.

``candles_daily`` stores exactly what the API returned, before ``clean_ohlcv``:
cleaning is a deterministic function of the read side (and depends on ``today``),
so storing a cleaned copy as well would be redundant and would freeze a
parameter that may change. The cleaned slice is already pinned in
``panel_daily``.

Contract notes:

* the key is ``(ticker, class_code, time)``; ``class_code`` defaults to
  ``TQBR`` so the current single-board semantics do not change, while the same
  ticker on another board never mixes with it;
* ``figi`` and ``source`` are provenance, not part of the key;
* every read uses ``FINAL``: ``ReplacingMergeTree(fetched_at)`` collapses
  duplicates only on merge, and a just-written row must be visible;
* a missing range returns a blank frame instead of raising — the file-based
  ``read_candles`` raised ``FileNotFoundError``, but "no history yet" is a
  normal state of a brand-new ClickHouse, not an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Sequence

import numpy as np
import pandas as pd

from tinvest.clickhouse.errors import ClickHouseStoreError
from tinvest.clickhouse.sql import query, query_df, utc, utc_or_none
from tinvest.client.frames import CandleFrame

#: The board every read filters on unless asked otherwise.
DEFAULT_CLASS_CODE: Final = "TQBR"

CANDLE_COLUMNS: Final = ("time", "open", "high", "low", "close", "volume")
_PRICE_COLUMNS: Final = ("open", "high", "low", "close")

_SELECT_BY_TICKER: Final = """
SELECT time, open, high, low, close, volume
FROM candles_daily FINAL
WHERE ticker = {ticker:String} AND class_code = {class_code:String}
""".strip()

_SELECT_BULK: Final = """
SELECT ticker, time, open, high, low, close, volume
FROM candles_daily FINAL
WHERE ticker IN {tickers:Array(String)} AND class_code = {class_code:String}
ORDER BY ticker, time
""".strip()

_STATE_SQL: Final = """
SELECT count(), min(time), max(time)
FROM candles_daily FINAL
WHERE ticker = {ticker:String} AND class_code = {class_code:String}
""".strip()

_COUNT_SQL: Final = """
SELECT count()
FROM candles_daily FINAL
WHERE class_code = {class_code:String}
""".strip()

_COUNT_TICKER_SQL: Final = """
SELECT count()
FROM candles_daily FINAL
WHERE ticker = {ticker:String} AND class_code = {class_code:String}
""".strip()


@dataclass(frozen=True)
class CandleState:
    """What one ticker already has in ClickHouse; ``None`` times mean "no rows"."""

    n_rows: int
    min_time: datetime | None
    max_time: datetime | None


def write_candles_daily(
    client: Any,
    ticker: str,
    frame: CandleFrame,
    *,
    class_code: str = DEFAULT_CLASS_CODE,
    figi: str = "",
    source: str = "api",
    fetched_at: datetime | None = None,
) -> int:
    """Upsert one ticker's candles; returns the number of written rows.

    ``fetched_at`` is overridable so a one-off file transfer (never part of the
    live path) can backdate its rows: newer API rows must always win.
    """
    data = pd.DataFrame(frame)
    if data.empty:
        return 0

    rows = _normalize(data, ticker=ticker)
    rows.insert(0, "ticker", str(ticker))
    rows.insert(1, "class_code", str(class_code))
    rows.insert(2, "figi", str(figi))
    rows["source"] = str(source)
    if fetched_at is not None:
        rows["fetched_at"] = utc(fetched_at)
    client.insert_df("candles_daily", rows)
    return len(rows)


def read_candles_daily(
    client: Any,
    ticker: str,
    *,
    class_code: str = DEFAULT_CLASS_CODE,
    start: datetime | None = None,
    end: datetime | None = None,
) -> CandleFrame:
    """All accumulated candles of one ticker, oldest first.

    Without ``start``/``end`` the whole stored history is read: the collection
    window is a minimum download window, never a cap on what analysis sees.
    """
    conditions: list[str] = []
    parameters: dict[str, Any] = {
        "ticker": str(ticker),
        "class_code": str(class_code),
    }
    if start is not None:
        conditions.append("time >= {start:DateTime64(3)}")
        parameters["start"] = utc(start)
    if end is not None:
        conditions.append("time <= {end:DateTime64(3)}")
        parameters["end"] = utc(end)
    sql = _SELECT_BY_TICKER
    if conditions:
        sql = f"{sql}\nAND {' AND '.join(conditions)}"
    sql = f"{sql}\nORDER BY time"
    return _as_candles(query_df(client, sql, parameters))


def read_candles_bulk(
    client: Any,
    tickers: Sequence[str],
    *,
    class_code: str = DEFAULT_CLASS_CODE,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[str, CandleFrame]:
    """Read many tickers in one query, grouped by ticker.

    One query per portfolio instead of one per ticker: the catalog and the panel
    are assembled from exactly the rows ClickHouse holds, not from an in-memory
    mixture of fresh downloads and old files. ``start``/``end`` bound the
    inclusive ``time`` range; when both are ``None`` the whole history is read
    and the SQL/parameters are unchanged from the historical query.
    """
    wanted = [str(ticker) for ticker in tickers]
    if not wanted:
        return {}
    conditions: list[str] = []
    parameters: dict[str, Any] = {
        "tickers": wanted,
        "class_code": str(class_code),
    }
    if start is not None:
        conditions.append("time >= {start:DateTime64(3)}")
        parameters["start"] = utc(start)
    if end is not None:
        conditions.append("time <= {end:DateTime64(3)}")
        parameters["end"] = utc(end)
    sql = _SELECT_BULK
    if conditions:
        sql = sql.replace(
            "ORDER BY ticker, time",
            f"AND {' AND '.join(conditions)}\nORDER BY ticker, time",
        )
    frame = query_df(client, sql, parameters)
    if frame.empty:
        return {}
    grouped: dict[str, CandleFrame] = {}
    for ticker, chunk in frame.groupby("ticker", sort=False):
        grouped[str(ticker)] = _as_candles(chunk.reset_index(drop=True))
    return grouped


def candle_state(
    client: Any,
    ticker: str,
    *,
    class_code: str = DEFAULT_CLASS_CODE,
) -> CandleState:
    """Row count and time bounds of one ticker, in one query."""
    result = query(
        client,
        _STATE_SQL,
        {"ticker": str(ticker), "class_code": str(class_code)},
    )
    if not result.result_rows:
        return CandleState(n_rows=0, min_time=None, max_time=None)
    count, start, end = result.result_rows[0]
    return CandleState(
        n_rows=int(count),
        min_time=utc_or_none(start),
        max_time=utc_or_none(end),
    )


def count_candles(
    client: Any,
    *,
    ticker: str | None = None,
    class_code: str = DEFAULT_CLASS_CODE,
) -> int:
    """How many rows are stored, for diagnostics and integration assertions."""
    if ticker is None:
        result = query(client, _COUNT_SQL, {"class_code": str(class_code)})
    else:
        result = query(
            client,
            _COUNT_TICKER_SQL,
            {"ticker": str(ticker), "class_code": str(class_code)},
        )
    if not result.result_rows:
        return 0
    return int(result.result_rows[0][0])


def _normalize(frame: pd.DataFrame, *, ticker: str) -> pd.DataFrame:
    """Validate and normalize one candle frame before the insert.

    A non-finite price (or a missing timestamp/volume) is an error: the API
    returns finite numbers, so a NaN here is a bug in the caller, and letting it
    through would poison ``avg()``/``quantile()`` in SQL.
    """
    missing = [column for column in CANDLE_COLUMNS if column not in frame.columns]
    if missing:
        raise ClickHouseStoreError(
            f"Candles of {ticker} are missing columns: {', '.join(missing)}"
        )
    rows = frame.loc[:, list(CANDLE_COLUMNS)].copy()

    times = pd.to_datetime(rows["time"], utc=True, errors="coerce")
    if times.isna().any():
        raise ClickHouseStoreError(f"Candles of {ticker} contain a missing time")
    rows["time"] = times

    for column in (*_PRICE_COLUMNS, "volume"):
        values = pd.to_numeric(rows[column], errors="coerce").to_numpy(dtype="float64")
        if not np.isfinite(values).all():
            raise ClickHouseStoreError(
                f"Candles of {ticker} contain a non-finite {column!r}; "
                "the API must return finite OHLCV"
            )
        rows[column] = values
    for column in _PRICE_COLUMNS:
        rows[column] = rows[column].astype("float64")
    rows["volume"] = rows["volume"].astype("int64")
    return rows


def _as_candles(frame: pd.DataFrame) -> CandleFrame:
    if frame.empty:
        return CandleFrame.blank()
    working = frame.loc[:, list(CANDLE_COLUMNS)].copy()
    working["time"] = pd.to_datetime(working["time"], utc=True)
    for column in _PRICE_COLUMNS:
        working[column] = working[column].astype("float64")
    working["volume"] = working["volume"].astype("int64")
    return CandleFrame.build(working)


__all__ = [
    "CANDLE_COLUMNS",
    "CandleState",
    "DEFAULT_CLASS_CODE",
    "candle_state",
    "count_candles",
    "read_candles_bulk",
    "read_candles_daily",
    "write_candles_daily",
]
