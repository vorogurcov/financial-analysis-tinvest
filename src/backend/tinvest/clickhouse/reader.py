"""Read published sample snapshots back from ClickHouse.

Every function takes an explicit ``sample_id`` or resolves the active snapshot
through ``sample_publications`` (the row with the latest ``published_at``). The
resolved id is always the first ``ORDER BY`` key, so the query reads one
contiguous range.

Queries use ``FINAL``: ``ReplacingMergeTree`` deduplicates only on merge, and a
Just-published row must be readable immediately.

Naive ``start``/``end`` datetimes are interpreted as UTC, matching the storage
axis. Reading is deliberately strict: with the store disabled, an explicit read
raises ``ClickHouseDisabled`` instead of returning an empty frame that would
look like "no data".

``publish`` may import this module; this module must not import ``publish`` or
the cycle ``publish <-> reader`` appears.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Sequence

import pandas as pd

from tinvest.clickhouse.client import get_client
from tinvest.clickhouse.errors import ClickHouseError, ClickHouseStoreError, SampleNotFound
from tinvest.research.panel import MarketFrame, PanelFrame

logger = logging.getLogger(__name__)

_PANEL_SELECT = """
SELECT ticker, time, open, high, low, close, volume, lot,
       sector, share_type, log_return
FROM panel_daily FINAL
""".strip()

_MARKET_SELECT = """
SELECT time, market_return, n_names
FROM market_daily FINAL
""".strip()

_ACTIVE_SQL = """
SELECT sample_id
FROM sample_publications FINAL
ORDER BY published_at DESC, sample_id DESC
LIMIT 1
""".strip()

_PUBLISHED_SQL = """
SELECT count()
FROM sample_publications FINAL
WHERE sample_id = {sid:String}
""".strip()

_PUBLICATIONS_SQL = """
SELECT sample_id, sample_fingerprint, return_jump, n_tickers, n_rows,
       panel_start, panel_end, content_schema, published_by, published_at
FROM sample_publications FINAL
ORDER BY published_at DESC, sample_id DESC
""".strip()

_COUNT_SQL = """
SELECT
  (SELECT count() FROM panel_daily  FINAL WHERE sample_id = {sid:String}) AS panel_rows,
  (SELECT count() FROM market_daily FINAL WHERE sample_id = {sid:String}) AS market_rows
""".strip()


def resolve_active_sample(*, client: Any | None = None) -> str | None:
    """The sample id with the latest publication, or None for an empty registry."""
    active = _client(client)
    result = _query(active, _ACTIVE_SQL)
    rows = result.result_rows
    if not rows:
        return None
    return str(rows[0][0])


def is_published(sample_id: str, *, client: Any | None = None) -> bool:
    """Whether ``sample_id`` already has a registry row."""
    active = _client(client)
    result = _query(active, _PUBLISHED_SQL, {"sid": sample_id})
    return bool(result.result_rows and int(result.result_rows[0][0]) > 0)


def read_publications(*, client: Any | None = None) -> pd.DataFrame:
    """Every registry row, newest first, with UTC timestamps."""
    active = _client(client)
    frame = _query_df(active, _PUBLICATIONS_SQL)
    for column in ("panel_start", "panel_end", "published_at"):
        frame[column] = pd.to_datetime(frame[column], utc=True)
    return frame


def read_panel(
    *,
    sample_id: str | None = None,
    tickers: Sequence[str] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    client: Any | None = None,
) -> PanelFrame:
    """Panel rows of one snapshot as a validated ``PanelFrame``."""
    active = _client(client)
    if tickers is not None and not tickers:
        return PanelFrame.blank()

    resolved = sample_id if sample_id is not None else resolve_active_sample(client=active)
    if resolved is None:
        return PanelFrame.blank()
    if sample_id is not None:
        _require_published(sample_id, client=active)

    conditions = ["sample_id = {sid:String}"]
    parameters: dict[str, Any] = {"sid": resolved}
    if start is not None:
        conditions.append("time >= {start:DateTime64(3)}")
        parameters["start"] = _utc(start)
    if end is not None:
        conditions.append("time <= {end:DateTime64(3)}")
        parameters["end"] = _utc(end)
    if tickers is not None:
        conditions.append("ticker IN {tickers:Array(String)}")
        parameters["tickers"] = [str(ticker) for ticker in tickers]

    sql = (
        f"{_PANEL_SELECT}\nWHERE {' AND '.join(conditions)}\nORDER BY ticker, time"
    )
    frame = _query_df(active, sql, parameters)
    return _as_panel(frame)


def read_market(
    *,
    sample_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    client: Any | None = None,
) -> MarketFrame:
    """Equal-weight market rows of one snapshot as a validated ``MarketFrame``."""
    active = _client(client)
    resolved = sample_id if sample_id is not None else resolve_active_sample(client=active)
    if resolved is None:
        return MarketFrame.blank()
    if sample_id is not None:
        _require_published(sample_id, client=active)

    conditions = ["sample_id = {sid:String}"]
    parameters: dict[str, Any] = {"sid": resolved}
    if start is not None:
        conditions.append("time >= {start:DateTime64(3)}")
        parameters["start"] = _utc(start)
    if end is not None:
        conditions.append("time <= {end:DateTime64(3)}")
        parameters["end"] = _utc(end)

    sql = f"{_MARKET_SELECT}\nWHERE {' AND '.join(conditions)}\nORDER BY time"
    frame = _query_df(active, sql, parameters)
    return _as_market(frame)


def count_rows(*, sample_id: str | None = None, client: Any | None = None) -> dict[str, int]:
    """Row counts of one snapshot; zeros when the registry is empty.

    An explicit id that was never published reports zeros rather than raising:
    the backfill ``--verify`` step needs to compare counts and fail on a
    mismatch, not on an exception.
    """
    active = _client(client)
    resolved = sample_id if sample_id is not None else resolve_active_sample(client=active)
    if resolved is None:
        return {"panel": 0, "market": 0}
    result = _query(active, _COUNT_SQL, {"sid": resolved})
    row = result.result_rows[0]
    return {"panel": int(row[0]), "market": int(row[1])}


def _client(client: Any | None) -> Any:
    return client if client is not None else get_client()


def _require_published(sample_id: str, *, client: Any) -> None:
    if not is_published(sample_id, client=client):
        raise SampleNotFound(f"Sample {sample_id} is not present in sample_publications")


def _query(client: Any, sql: str, parameters: dict[str, Any] | None = None) -> Any:
    try:
        return client.query(sql, parameters=parameters)
    except ClickHouseError:
        raise
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseStoreError(f"ClickHouse query failed: {exc}") from exc


def _query_df(
    client: Any, sql: str, parameters: dict[str, Any] | None = None
) -> pd.DataFrame:
    try:
        return client.query_df(sql, parameters=parameters)
    except ClickHouseError:
        raise
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseStoreError(f"ClickHouse query failed: {exc}") from exc


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _as_panel(frame: pd.DataFrame) -> PanelFrame:
    working = frame.copy()
    working["time"] = pd.to_datetime(working["time"], utc=True)
    for column in ("open", "high", "low", "close"):
        working[column] = working[column].astype("float64")
    # NULL -> NaN, the exact inverse of the publisher's NaN -> NULL.
    working["log_return"] = pd.to_numeric(working["log_return"], errors="coerce").astype(
        "float64"
    )
    working["volume"] = working["volume"].astype("int64")
    working["lot"] = working["lot"].astype("int64")
    for column in ("ticker", "sector", "share_type"):
        working[column] = working[column].astype(str)
    return PanelFrame.build(working)


def _as_market(frame: pd.DataFrame) -> MarketFrame:
    working = frame.copy()
    working["time"] = pd.to_datetime(working["time"], utc=True)
    working["market_return"] = working["market_return"].astype("float64")
    working["n_names"] = working["n_names"].astype("int64")
    return MarketFrame.build(working)
