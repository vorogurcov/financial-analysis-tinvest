"""Exceptions raised by the optional ClickHouse analytics store."""

from __future__ import annotations


class ClickHouseError(RuntimeError):
    """Base class for every ClickHouse failure."""


class ClickHouseDisabled(ClickHouseError):
    """TINVEST_CLICKHOUSE_HOST is empty; the store is intentionally off."""


class ClickHouseUnavailable(ClickHouseError):
    """The server could not be reached; the cached client was reset."""


class ClickHouseStoreError(ClickHouseError):
    """Schema, conversion or insert failed."""


class SampleNotFound(ClickHouseError):
    """An explicit sample_id is absent from sample_publications."""


class CatalogNotFound(ClickHouseError):
    """An explicit catalog_id is absent from universe_builds."""
