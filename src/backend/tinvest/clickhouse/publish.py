"""Publish one research sample snapshot to ClickHouse.

The panel is a property of the sample, not of a run, so this module writes on a
change of content rather than on every experiment. The write order is
``panel_daily`` → ``market_daily`` → ``sample_publications``: the registry row
is the commit marker. A process that dies between inserts leaves no registry
row; the next publication overwrites the panel (``ReplacingMergeTree`` collapses
the duplicate) and the registry appears exactly once.

Every value reaches the server through a bounded conversion: non-finite OHLCV is
an error, a jump-filtered ``log_return`` becomes NULL, never NaN — otherwise
``avg()``/``quantile()`` in SQL would silently break.
"""

from __future__ import annotations

from datetime import datetime
import logging
import os
import socket
from typing import Any

import numpy as np
import pandas as pd

from tinvest.clickhouse.client import get_client, reset_client
from tinvest.clickhouse.config import clickhouse_settings
from tinvest.clickhouse.errors import (
    ClickHouseError,
    ClickHouseStoreError,
    ClickHouseUnavailable,
)
from tinvest.clickhouse.identity import (
    CONTENT_SCHEMA,
    MARKET_COLUMNS,
    PANEL_COLUMNS,
    sample_content_id,
)
from tinvest.clickhouse.migrate import ensure_schema
from tinvest.clickhouse.reader import is_published
from tinvest.common.cancel import RunCancelled, check_cancel
from tinvest.execution.model import SampleBundle, sample_meta

logger = logging.getLogger(__name__)

_PRICE_COLUMNS = ("open", "high", "low", "close")


def publish_sample(
    bundle: SampleBundle,
    *,
    return_jump: float | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Publish one sample snapshot to ClickHouse.

    Returns run artifacts (``[]`` when the store is disabled or the sample is
    already published). Raises ``ClickHouseError`` on a real failure; the
    caller decides the run policy.
    """
    settings = clickhouse_settings()
    if settings is None:
        logger.debug("ClickHouse is disabled; the sample was not published")
        return []

    panel = pd.DataFrame(bundle.panel)
    if panel.empty:
        logger.info("The sample panel is empty; nothing to publish")
        return []

    sample_id = sample_content_id(bundle)
    meta = sample_meta(bundle)
    jump = float(return_jump if return_jump is not None else bundle.key.return_jump)

    try:
        client = get_client()
        ensure_schema(client)
        if not force and is_published(sample_id, client=client):
            logger.info("Sample %s is already published", sample_id)
            return []

        check_cancel()
        panel_rows = _panel_rows(panel, sample_id=sample_id)
        client.insert_df("panel_daily", panel_rows)
        artifacts = [_artifact("panel_daily", len(panel_rows), sample_id)]

        check_cancel()
        market_rows = _market_rows(pd.DataFrame(bundle.market), sample_id=sample_id)
        if market_rows.empty:
            # An empty insert is pointless; equal_weight_market simply did not
            # reach 80% coverage on any day. The registry row is still written.
            logger.warning("Market series is empty; market_daily was not written")
        else:
            client.insert_df("market_daily", market_rows)
        artifacts.append(_artifact("market_daily", len(market_rows), sample_id))

        _register_publication(client, sample_id=sample_id, meta=meta, return_jump=jump)
        artifacts.append(_artifact("sample_publications", 1, sample_id))
        logger.info(
            "Published sample %s to ClickHouse (%s panel rows, %s market rows)",
            sample_id,
            len(panel_rows),
            len(market_rows),
        )
        return artifacts
    except RunCancelled:
        # The service turns this into "canceled"; a partial snapshot is repaired
        # by the next publication of the same sample.
        raise
    except ClickHouseUnavailable:
        reset_client()
        raise
    except ClickHouseError:
        raise
    except Exception as exc:  # noqa: BLE001 — conversion or driver failure
        raise ClickHouseStoreError(
            f"Failed to publish sample {sample_id}: {exc}"
        ) from exc


def _artifact(table: str, rows: int, sample_id: str) -> dict[str, Any]:
    return {
        "kind": "clickhouse",
        "table": table,
        "rows": int(rows),
        "sample_id": sample_id,
        "status": "written",
    }


def _panel_rows(panel: pd.DataFrame, *, sample_id: str) -> pd.DataFrame:
    frame = panel.loc[:, list(PANEL_COLUMNS)].copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    frame["log_return"] = _nullable_float(frame["log_return"])
    _require_finite(frame, _PRICE_COLUMNS)
    frame["volume"] = frame["volume"].astype("int64")
    frame["lot"] = frame["lot"].astype("int32")
    for column in ("ticker", "sector", "share_type"):
        frame[column] = frame[column].astype(str)
    frame.insert(0, "sample_id", sample_id)
    return frame


def _market_rows(market: pd.DataFrame, *, sample_id: str) -> pd.DataFrame:
    frame = market.loc[:, list(MARKET_COLUMNS)].copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    frame["market_return"] = frame["market_return"].astype("float64")
    frame["n_names"] = frame["n_names"].astype("int32")
    frame.insert(0, "sample_id", sample_id)
    return frame


def _nullable_float(series: pd.Series) -> pd.Series:
    """``NaN -> None`` in an object column.

    The object dtype is mandatory: a float column would hand ``NaN`` to the
    driver, which stores it in ``Nullable(Float64)`` as NaN instead of NULL and
    poisons ``avg()``/``quantile()``. ``Series.where(..., None)`` is not enough
    with modern pandas — it keeps NaN — so the replacement is explicit.
    """
    values = pd.to_numeric(series, errors="coerce").to_numpy(dtype="float64")
    return pd.Series(
        [float(value) if np.isfinite(value) else None for value in values],
        index=series.index,
        dtype=object,
    )


def _require_finite(frame: pd.DataFrame, columns: tuple[str, ...]) -> None:
    for column in columns:
        values = frame[column].to_numpy(dtype="float64", copy=False)
        if not np.isfinite(values).all():
            raise ClickHouseStoreError(
                f"Panel column {column!r} contains non-finite values; "
                "OHLCV must be clean before publication"
            )


def _register_publication(
    client: Any,
    *,
    sample_id: str,
    meta: dict[str, Any],
    return_jump: float,
) -> None:
    client.insert(
        "sample_publications",
        [
            [
                sample_id,
                str(meta["fingerprint"]),
                return_jump,
                int(meta["n_tickers"]),
                int(meta["n_rows"]),
                _parse_utc(meta["start"]),
                _parse_utc(meta["end"]),
                CONTENT_SCHEMA,
                f"{socket.gethostname()}:{os.getpid()}",
            ]
        ],
        column_names=[
            "sample_id",
            "sample_fingerprint",
            "return_jump",
            "n_tickers",
            "n_rows",
            "panel_start",
            "panel_end",
            "content_schema",
            "published_by",
        ],
    )


def _parse_utc(value: str | None) -> datetime:
    if not value:
        raise ClickHouseStoreError("sample_meta has no start/end timestamp to publish")
    parsed = pd.Timestamp(value)
    if parsed.tzinfo is None:
        parsed = parsed.tz_localize("UTC")
    return parsed.tz_convert("UTC").to_pydatetime()
