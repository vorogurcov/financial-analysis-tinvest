"""Optional PostgreSQL support for the small, mutable application state.

Only run metadata lives here. Market data (candles, panels, parquet/CSV files)
stays in the file cache on purpose: it is large, append-only and rewritten by
analytics, which is the opposite of what a transactional row store is good at.
"""

from tinvest.db.config import database_url, normalize_dsn, redact_dsn, store_kind

__all__ = ["database_url", "normalize_dsn", "redact_dsn", "store_kind"]
