"""Small query helpers shared by the market-data layer.

The style mirrors :mod:`tinvest.clickhouse.reader`: the client is always passed
explicitly, queries are parameterized, a driver failure becomes
``ClickHouseStoreError`` and an already typed ``ClickHouseError`` is re-raised
unchanged.

This module is deliberately tiny and import-free (except for ``errors``): it
exists so ``candles``, ``catalog`` and ``journals`` do not each copy the same
three wrappers. It is not part of the public contract.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pandas as pd

from tinvest.clickhouse.errors import ClickHouseError, ClickHouseStoreError


def query(client: Any, sql: str, parameters: dict[str, Any] | None = None) -> Any:
    try:
        return client.query(sql, parameters=parameters)
    except ClickHouseError:
        raise
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseStoreError(f"ClickHouse query failed: {exc}") from exc


def query_df(
    client: Any, sql: str, parameters: dict[str, Any] | None = None
) -> pd.DataFrame:
    try:
        return client.query_df(sql, parameters=parameters)
    except ClickHouseError:
        raise
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseStoreError(f"ClickHouse query failed: {exc}") from exc


def utc(value: datetime) -> datetime:
    """Interpret a naive datetime as UTC and normalize an aware one."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def utc_or_none(value: object) -> datetime | None:
    """Normalize a value the driver returned (often naive UTC) or None."""
    if value is None or pd.isna(value):
        return None
    return utc(pd.Timestamp(value).to_pydatetime())
