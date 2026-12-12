"""Layer-1 universe catalog: snapshots by ``catalog_id`` plus the API feed.

The catalog is a property of the portfolio composition, so it is stored as a
snapshot keyed by a content hash (``catalog_id``) instead of one global file:
two portfolios built at the same time no longer overwrite each other (the
file-based P1-5 limitation). The commit order is ``universe_catalog`` →
``fetch_errors`` → ``universe_builds``: the registry row is the marker, exactly
like ``sample_publications`` for a panel snapshot.

``included_tickers`` is the replacement of the file-based helper used by the
API and the TUI picker. It lets ``ClickHouseDisabled``/``ClickHouseUnavailable``
propagate: the HTTP layer decides that an unavailable catalog is a ``503``, not
an empty list that shadows a misconfiguration.
"""

from __future__ import annotations

import os
import socket
from typing import Any, Final, Sequence

import pandas as pd

from tinvest.clickhouse.client import get_client
from tinvest.clickhouse.errors import CatalogNotFound
from tinvest.clickhouse.identity import (
    CATALOG_CONTENT_SCHEMA,
    CATALOG_COLUMNS,
    catalog_content_id,
)
from tinvest.clickhouse.sql import query, query_df
from tinvest.research.universe import UniverseFrame

_STRING_COLUMNS: Final = (
    "ticker",
    "figi",
    "name",
    "class_code",
    "currency",
    "country_of_risk",
    "sector",
    "share_type",
    "exclude_reason",
)
_FLAG_COLUMNS: Final = (
    "div_yield_flag",
    "liquidity_flag",
    "short_enabled_flag",
    "included",
)

_SELECT_CATALOG: Final = """
SELECT catalog_id, ticker, figi, name, class_code, currency, country_of_risk, lot,
       sector, share_type, issue_size, nominal, div_yield_flag, liquidity_flag,
       short_enabled_flag, ipo_date, included, exclude_reason
FROM universe_catalog FINAL
WHERE catalog_id = {catalog_id:String}
ORDER BY ticker
""".strip()

_LATEST_SQL: Final = """
SELECT catalog_id
FROM universe_builds FINAL
ORDER BY built_at DESC, catalog_id DESC
LIMIT 1
""".strip()

_BUILD_EXISTS_SQL: Final = """
SELECT count()
FROM universe_builds FINAL
WHERE catalog_id = {catalog_id:String}
""".strip()

_FETCH_ERRORS_SQL: Final = """
SELECT ticker, figi, stage, error, occurred_at
FROM fetch_errors
WHERE catalog_id = {catalog_id:String}
ORDER BY occurred_at, ticker
""".strip()


def publish_catalog(
    client: Any,
    catalog: UniverseFrame,
    *,
    tickers: Sequence[str],
    min_bars: int,
    fetch_errors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Write one catalog snapshot and return run artifacts.

    An empty catalog writes no snapshot rows but still records the build, so an
    empty portfolio stays auditable instead of invisible.
    """
    catalog_id = catalog_content_id(catalog)
    imported = [str(ticker) for ticker in tickers]

    n_rows = 0
    if not catalog.empty:
        rows = _catalog_rows(catalog, catalog_id=catalog_id)
        client.insert_df("universe_catalog", rows)
        n_rows = len(rows)
    artifacts = [_artifact("universe_catalog", n_rows, catalog_id)]

    if fetch_errors:
        client.insert(
            "fetch_errors",
            [_fetch_error_row(catalog_id, error) for error in fetch_errors],
            column_names=["catalog_id", "ticker", "figi", "stage", "error"],
        )
        artifacts.append(_artifact("fetch_errors", len(fetch_errors), catalog_id))

    n_included = int(catalog["included"].astype(bool).sum()) if n_rows else 0
    client.insert(
        "universe_builds",
        [
            [
                catalog_id,
                imported,
                max(0, int(min_bars)),
                n_rows,
                n_included,
                CATALOG_CONTENT_SCHEMA,
                f"{socket.gethostname()}:{os.getpid()}",
            ]
        ],
        column_names=[
            "catalog_id",
            "tickers",
            "min_bars",
            "n_tickers",
            "n_included",
            "content_schema",
            "built_by",
        ],
    )
    artifacts.append(_artifact("universe_builds", 1, catalog_id))
    return artifacts


def read_catalog(client: Any, *, catalog_id: str | None = None) -> UniverseFrame:
    """One catalog snapshot, normalized exactly like the file-based reader.

    ``catalog_id=None`` resolves the latest build (the "last builder wins" API
    semantics) and returns a blank frame when no build exists. An explicit
    unknown id raises ``CatalogNotFound``: silently returning blank would hide a
    typo in an id.
    """
    resolved = catalog_id if catalog_id is not None else latest_catalog_id(client)
    if resolved is None:
        return UniverseFrame.blank()
    frame = query_df(client, _SELECT_CATALOG, {"catalog_id": str(resolved)})
    if frame.empty:
        # An empty catalog writes a registry row and no snapshot rows, so an
        # explicit id that exists in the registry is a blank catalog, not a
        # typo. Only an id absent from universe_builds is an error.
        if catalog_id is not None and not _build_exists(client, catalog_id):
            raise CatalogNotFound(
                f"Catalog {catalog_id} is not present in universe_builds"
            )
        return UniverseFrame.blank()
    return _as_catalog(frame)


def _build_exists(client: Any, catalog_id: str) -> bool:
    result = query(client, _BUILD_EXISTS_SQL, {"catalog_id": str(catalog_id)})
    return bool(result.result_rows and int(result.result_rows[0][0]) > 0)


def latest_catalog_id(client: Any) -> str | None:
    """The catalog id of the newest build, or None for an empty registry."""
    result = query(client, _LATEST_SQL)
    if not result.result_rows:
        return None
    return str(result.result_rows[0][0])


def included_tickers(*, client: Any | None = None) -> list[dict[str, str]]:
    """Included instruments of the latest catalog, sorted by ticker.

    ``client=None`` uses the environment client, so a disabled store raises
    ``ClickHouseDisabled`` and an unreachable one ``ClickHouseUnavailable``;
    both propagate to the caller on purpose.
    """
    active = client if client is not None else get_client()
    catalog = read_catalog(active)
    if catalog.empty:
        return []
    included = catalog.loc[catalog["included"].astype(bool)].sort_values(
        "ticker",
        kind="mergesort",
    )
    return [
        {
            "ticker": str(row.ticker),
            "name": str(row.name),
            "sector": str(row.sector),
        }
        for row in included.itertuples(index=False)
    ]


def read_fetch_errors(
    client: Any,
    *,
    catalog_id: str | None = None,
) -> pd.DataFrame:
    """The append-only download-error journal of one catalog build."""
    columns = ["ticker", "figi", "stage", "error", "occurred_at"]
    resolved = catalog_id if catalog_id is not None else latest_catalog_id(client)
    if resolved is None:
        return pd.DataFrame(columns=columns)
    frame = query_df(client, _FETCH_ERRORS_SQL, {"catalog_id": str(resolved)})
    if frame.empty:
        return pd.DataFrame(columns=columns)
    frame["occurred_at"] = pd.to_datetime(frame["occurred_at"], utc=True)
    return frame.loc[:, columns].reset_index(drop=True)


def _catalog_rows(catalog: UniverseFrame, *, catalog_id: str) -> pd.DataFrame:
    frame = pd.DataFrame(catalog).loc[:, list(CATALOG_COLUMNS)].copy()
    frame.insert(0, "catalog_id", str(catalog_id))
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True).astype(
        "datetime64[ns, UTC]"
    )
    frame["lot"] = frame["lot"].astype("int32")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in _FLAG_COLUMNS:
        frame[flag] = frame[flag].astype(bool)
    for column in _STRING_COLUMNS:
        frame[column] = frame[column].astype(str)
    return frame


def _fetch_error_row(catalog_id: str, error: dict[str, Any]) -> list[str]:
    return [
        str(catalog_id),
        str(error.get("ticker", "")),
        str(error.get("figi", "")),
        str(error.get("stage", "")),
        str(error.get("error", "")),
    ]


def _as_catalog(frame: pd.DataFrame) -> UniverseFrame:
    working = frame.loc[:, list(CATALOG_COLUMNS)].copy()
    working["ipo_date"] = pd.to_datetime(
        working["ipo_date"], utc=True
    ).astype("datetime64[ns, UTC]")
    working["lot"] = working["lot"].astype("int64")
    working["issue_size"] = working["issue_size"].astype("int64")
    working["nominal"] = working["nominal"].astype("float64")
    for flag in _FLAG_COLUMNS:
        working[flag] = working[flag].astype(bool)
    for column in _STRING_COLUMNS:
        working[column] = working[column].astype(str)
    return UniverseFrame.build(working)


def _artifact(table: str, rows: int, catalog_id: str) -> dict[str, Any]:
    return {
        "kind": "clickhouse",
        "table": table,
        "rows": int(rows),
        "catalog_id": catalog_id,
        "status": "written",
    }


__all__ = [
    "included_tickers",
    "latest_catalog_id",
    "publish_catalog",
    "read_catalog",
    "read_fetch_errors",
]
