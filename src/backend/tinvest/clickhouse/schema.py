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

``0002_market_source`` (see :mod:`tinvest.market`) turns ClickHouse into the
single source of truth for market data, so three more rules apply there:

* ``candles_daily`` keys on ``(ticker, class_code, time)``: the same ticker on
  another board must not mix with ``TQBR`` history. Adding a column to a
  ``ReplacingMergeTree`` key later means recreating the table, not ``ALTER``.
* ``figi`` is provenance, not a key: a figi can change after a delisting and a
  releisting, which would make the stored history irreproducible.
* Every read of layer 1 uses ``FINAL``: ``ReplacingMergeTree`` collapses
  duplicates only on merge, and a just-written row must be visible.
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

#: Layer 1: raw daily candles, as the API returned them (before ``clean_ohlcv``).
_CANDLES_DAILY: Final = """
CREATE TABLE IF NOT EXISTS candles_daily
(
    ticker      LowCardinality(String),
    class_code  LowCardinality(String) DEFAULT 'TQBR',
    figi        String DEFAULT '',
    time        DateTime64(3, 'UTC'),
    open        Float64,
    high        Float64,
    low         Float64,
    close       Float64,
    volume      Int64,
    source      LowCardinality(String) DEFAULT 'api',
    fetched_at  DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(fetched_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (ticker, class_code, time)
""".strip()

#: Layer 1: one snapshot of the universe catalog per content id.
_UNIVERSE_CATALOG: Final = """
CREATE TABLE IF NOT EXISTS universe_catalog
(
    catalog_id         String,
    ticker             LowCardinality(String),
    figi               String,
    name               String,
    class_code         LowCardinality(String),
    currency           LowCardinality(String),
    country_of_risk    LowCardinality(String),
    lot                Int32,
    sector             LowCardinality(String),
    share_type         LowCardinality(String),
    issue_size         Int64,
    nominal            Float64,
    div_yield_flag     Bool,
    liquidity_flag     Bool,
    short_enabled_flag Bool,
    ipo_date           DateTime64(3, 'UTC'),
    included           Bool,
    exclude_reason     LowCardinality(String),
    inserted_at        DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (catalog_id, ticker)
""".strip()

#: Layer 1: the catalog commit marker, one row per build.
_UNIVERSE_BUILDS: Final = """
CREATE TABLE IF NOT EXISTS universe_builds
(
    catalog_id     String,
    tickers        Array(String),
    min_bars       UInt32,
    n_tickers      UInt32,
    n_included     UInt32,
    content_schema UInt8 DEFAULT 1,
    built_by       String DEFAULT '',
    built_at       DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(built_at)
ORDER BY catalog_id
""".strip()

#: Layer 1: append-only journal of failed downloads (history is valuable).
_FETCH_ERRORS: Final = """
CREATE TABLE IF NOT EXISTS fetch_errors
(
    catalog_id  String,
    ticker      LowCardinality(String),
    figi        String,
    stage       LowCardinality(String),
    error       String,
    occurred_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = MergeTree
ORDER BY (catalog_id, ticker, occurred_at)
""".strip()

#: Layer 1: jump-filtered returns, one row per dropped observation.
_DROPPED_RETURNS: Final = """
CREATE TABLE IF NOT EXISTS dropped_returns
(
    sample_id     String,
    ticker        LowCardinality(String),
    time          DateTime64(3, 'UTC'),
    close_prev    Float64,
    close         Float64,
    simple_return Float64,
    reason        LowCardinality(String),
    inserted_at   DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (sample_id, ticker, time)
""".strip()

#: ``(version, statements)`` pairs. Append-only.
CH_MIGRATIONS: Final = (
    ("0001_initial", (_SAMPLE_PUBLICATIONS, _PANEL_DAILY, _MARKET_DAILY)),
    (
        "0002_market_source",
        (
            _CANDLES_DAILY,
            _UNIVERSE_CATALOG,
            _UNIVERSE_BUILDS,
            _FETCH_ERRORS,
            _DROPPED_RETURNS,
        ),
    ),
)
