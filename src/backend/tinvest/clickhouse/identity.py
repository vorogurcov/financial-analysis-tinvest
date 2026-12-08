"""Content identity of a research sample.

Two identities exist for a sample and they answer different questions:

``sample_fingerprint`` (``execution.runner.sample_meta``)
    Structural: tickers, date range and row count. Cheap and already stored in
    ``run.sample_fingerprint``, but it ignores ``return_jump`` and cannot see a
    corrected historical price that keeps the row count, so it must never be
    used as an idempotency key.

``sample_id`` (this module)
    Content: a hash of the actual panel and market bytes the analytics consume,
    plus the hash schema version. Republishing genuinely different data is
    therefore never skipped.

``return_jump`` is not part of the hash on purpose: if the filter changed but
no return was dropped, the data is identical and skipping the publication is
correct. The parameter is kept in ``sample_publications`` as metadata.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final

import pandas as pd

if TYPE_CHECKING:
    from tinvest.execution.sample import SampleBundle

#: Version of the hashing algorithm itself. Bump it when the bytes below change.
CONTENT_SCHEMA: Final = 1

PANEL_COLUMNS: Final = (
    "ticker",
    "time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "lot",
    "sector",
    "share_type",
    "log_return",
)
MARKET_COLUMNS: Final = ("time", "market_return", "n_names")

_DOMAIN: Final = b"tinvest-sample-v1\0"


def sample_content_id(bundle: SampleBundle) -> str:
    """Content identity of a sample: panel + market + schema version.

    Structural identity (``sample_meta``) is not enough for idempotency: it
    ignores ``return_jump`` and cannot see corrected historical prices. This
    hash covers the actual bytes the analytics will consume, so republishing
    a genuinely different sample is never skipped.
    """
    panel = _canonical_frame(bundle.panel, PANEL_COLUMNS, sort_by=("ticker", "time"))
    market = _canonical_frame(bundle.market, MARKET_COLUMNS, sort_by=("time",))

    digest = hashlib.sha256()
    digest.update(_DOMAIN)
    digest.update(bytes([CONTENT_SCHEMA]))
    for frame in (panel, market):
        # Column names are hashed too: a future schema change that reorders or
        # renames columns must not silently produce the same id.
        digest.update("|".join(frame.columns).encode("utf-8"))
        hashes = pd.util.hash_pandas_object(frame, index=False).to_numpy("uint64")
        digest.update(hashes.tobytes())
    return f"sha256:{digest.hexdigest()[:32]}"


def _canonical_frame(
    data: object,
    columns: tuple[str, ...],
    *,
    sort_by: tuple[str, ...],
) -> pd.DataFrame:
    """Stable bytes for one frame: fixed columns, UTC-naive time, sorted rows.

    Naive input timestamps are interpreted as UTC, exactly like the reader
    interprets naive ``start``/``end`` arguments.
    """
    frame = pd.DataFrame(data).loc[:, list(columns)].copy()
    frame = frame.sort_values(list(sort_by), kind="stable").reset_index(drop=True)
    times = pd.to_datetime(frame["time"], utc=True)
    frame["time"] = times.dt.tz_convert("UTC").dt.tz_localize(None)
    for column in frame.columns:
        if frame[column].dtype == object:
            frame[column] = frame[column].astype(str)
    return frame
