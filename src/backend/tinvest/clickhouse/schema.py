"""ClickHouse schema and the ordered list of migrations.

The migration list is append-only: an already published version is never
edited, a new tuple is appended at the end. ``MIGRATIONS_TABLE`` is created by
:func:`tinvest.clickhouse.migrate.ensure_schema` before any version is read and
is intentionally absent from ``CH_MIGRATIONS``.

Why the shape below:

* ``sample_id`` first in ``ORDER BY`` clusters one snapshot into a single range,
  so ``WHERE sample_id = ...`` reads one contiguous slice. ``ReplacingMergeTree``
  deduplicates within ``(sample_id, ticker, time)``, which makes republishing
  the same content idempotent and keeps different snapshots apart.
* Partitions use the Moscow month: the trading session lives in
  ``Europe/Moscow``, and ``toYYYYMM(time)`` over UTC would push the last
  trading day of a month into the previous partition.
* ``Nullable`` is used only for ``log_return``, the single column with a
  legitimate gap (a jump-filtered return). OHLCV is complete after
  ``clean_ohlcv``; a non-finite price is bad data, not an excuse for NULL.
* ``LowCardinality`` on ``ticker``/``sector``/``share_type`` keeps dictionaries
  small and grouping fast.
* ``sample_fingerprint`` lives in ``sample_publications``, not in
  ``panel_daily``: provenance belongs to one row per sample and must not widen
  the panel key.
"""

from __future__ import annotations

from typing import Final

MIGRATIONS_TABLE: Final = """
CREATE TABLE IF NOT EXISTS ch_schema_migrations
(
    version    String,
    applied_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(applied_at)
ORDER BY version
""".strip()

_SAMPLE_PUBLICATIONS: Final = """
CREATE TABLE IF NOT EXISTS sample_publications
(
    sample_id          String,
    sample_fingerprint String,
    return_jump        Float64,
    n_tickers          UInt32,
    n_rows             UInt64,
    panel_start        DateTime64(3, 'UTC'),
    panel_end          DateTime64(3, 'UTC'),
    content_schema     UInt8 DEFAULT 1,
    published_by       String DEFAULT '',
    published_at       DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(published_at)
ORDER BY sample_id
""".strip()

_PANEL_DAILY: Final = """
CREATE TABLE IF NOT EXISTS panel_daily
(
    sample_id          String,
    ticker             LowCardinality(String),
    time               DateTime64(3, 'UTC'),
    open               Float64,
    high               Float64,
    low                Float64,
    close              Float64,
    volume             Int64,
    lot                Int32,
    sector             LowCardinality(String),
    share_type         LowCardinality(String),
    log_return         Nullable(Float64),
    inserted_at        DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (sample_id, ticker, time)
""".strip()

_MARKET_DAILY: Final = """
CREATE TABLE IF NOT EXISTS market_daily
(
    sample_id     String,
    time          DateTime64(3, 'UTC'),
    market_return Float64,
    n_names       Int32,
    inserted_at   DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (sample_id, time)
""".strip()

#: ``(version, statements)`` pairs. Append-only.
CH_MIGRATIONS: Final = (
    ("0001_initial", (_SAMPLE_PUBLICATIONS, _PANEL_DAILY, _MARKET_DAILY)),
)
