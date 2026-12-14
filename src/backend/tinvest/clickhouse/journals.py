"""Layer-1 journals: jump-filtered returns per published sample.

The file-based pipeline rewrote ``dropped_returns.csv`` on every panel build, so
two portfolios erased each other's evidence. Here the journal is keyed by
``sample_id`` — the same content identity the panel snapshot uses — so it is
idempotent and never loses rows of another sample.
"""

from __future__ import annotations

from typing import Any, Final

import pandas as pd

from tinvest.clickhouse.sql import query_df

DROPPED_COLUMNS: Final = (
    "ticker",
    "time",
    "close_prev",
    "close",
    "simple_return",
    "reason",
)

_SELECT_SQL: Final = """
SELECT ticker, time, close_prev, close, simple_return, reason
FROM dropped_returns FINAL
WHERE sample_id = {sample_id:String}
ORDER BY ticker, time
""".strip()


def write_dropped_returns(client: Any, sample_id: str, dropped: pd.DataFrame) -> int:
    """Upsert the dropped-return rows of one sample; returns the row count."""
    data = pd.DataFrame(dropped)
    if data.empty:
        return 0
    missing = [column for column in DROPPED_COLUMNS if column not in data.columns]
    if missing:
        raise ValueError(
            f"dropped_returns frame is missing columns: {', '.join(missing)}"
        )

    rows = data.loc[:, list(DROPPED_COLUMNS)].copy()
    rows.insert(0, "sample_id", str(sample_id))
    rows["ticker"] = rows["ticker"].astype(str)
    rows["time"] = pd.to_datetime(rows["time"], utc=True)
    for column in ("close_prev", "close", "simple_return"):
        rows[column] = rows[column].astype("float64")
    rows["reason"] = rows["reason"].astype(str)
    client.insert_df("dropped_returns", rows)
    return len(rows)


def read_dropped_returns(client: Any, sample_id: str) -> pd.DataFrame:
    """Every dropped return of one sample, empty frame when there were none."""
    frame = query_df(client, _SELECT_SQL, {"sample_id": str(sample_id)})
    if frame.empty:
        return pd.DataFrame(columns=list(DROPPED_COLUMNS))
    working = frame.loc[:, list(DROPPED_COLUMNS)].copy()
    working["time"] = pd.to_datetime(working["time"], utc=True)
    for column in ("close_prev", "close", "simple_return"):
        working[column] = working[column].astype("float64")
    for column in ("ticker", "reason"):
        working[column] = working[column].astype(str)
    return working.reset_index(drop=True)


__all__ = ["DROPPED_COLUMNS", "read_dropped_returns", "write_dropped_returns"]
