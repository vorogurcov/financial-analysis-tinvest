"""Fetch daily candles from the T-Invest API into a typed frame."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pandas as pd
from t_tech.invest import CandleInterval, Client
from t_tech.invest.utils import now, quotation_to_decimal

from tinvest.client.frames import CandleFrame


@dataclass(frozen=True)
class FetchConfig:
    """Which instrument and window to download.

    The API token stays outside this dataclass and is passed to :func:`fetch_candles`.
    """

    ticker: str = "SBER"
    lookback_days: int = 365
    class_code: str = "TQBR"
    interval: CandleInterval = CandleInterval.CANDLE_INTERVAL_DAY
    figi: str | None = None

    def __post_init__(self) -> None:
        ticker = self.ticker.strip().upper()
        if not ticker:
            raise ValueError("ticker must be non-empty")
        object.__setattr__(self, "ticker", ticker)
        if self.lookback_days < 1:
            raise ValueError("lookback_days must be at least 1")
        if not self.class_code.strip():
            raise ValueError("class_code must be non-empty")
        figi = self.figi.strip() if isinstance(self.figi, str) else self.figi
        if figi == "":
            figi = None
        object.__setattr__(self, "figi", figi)


def fetch_candles(
    token: str,
    config: FetchConfig | None = None,
    *,
    allow_empty: bool = False,
    since: datetime | None = None,
    until: datetime | None = None,
) -> CandleFrame:
    """Resolve the ticker on the configured board and download daily candles.

    When ``figi`` is set on the config, candles are fetched with that identifier
    and ``find_instrument`` is not called.

    ``since`` overrides the computed window start (``end - lookback_days``) and
    is how the incremental collector asks for "only the tail after the last
    stored bar". ``until`` caps the window end and is always clamped to ``now()``
    so a selected ``end=today`` never asks the API for future candles.
    ``allow_empty=True`` turns an empty API answer into a blank frame instead of
    an error: a top-up with no new bars is a normal outcome. The defaults
    preserve the historical behaviour byte for byte.
    """
    settings = config or FetchConfig()
    if not token.strip():
        raise ValueError("token must be non-empty")

    current = _as_utc(now())
    if until is not None:
        end = min(_as_utc(until), current)
    else:
        end = current
    start = _window_start(settings, since=since, end=end)
    if start >= end:
        # The API rejects an inverted window; there is nothing to download.
        if allow_empty:
            return CandleFrame.blank()
        raise RuntimeError(
            "Candle window is empty: 'since' must be earlier than the current time."
        )

    with Client(token) as client:
        if settings.figi is not None:
            instrument_id = settings.figi
        else:
            found = client.instruments.find_instrument(query=settings.ticker)
            matches = [
                item
                for item in found.instruments
                if item.ticker == settings.ticker and item.class_code == settings.class_code
            ]
            if not matches:
                raise LookupError(
                    f"Instrument {settings.ticker} on {settings.class_code} was not found."
                )
            instrument_id = matches[0].figi

        candles = list(
            client.get_all_candles(
                instrument_id=instrument_id,
                from_=start,
                to=end,
                interval=settings.interval,
            )
        )

    frame = _candles_to_frame(candles)
    if frame.empty and not allow_empty:
        raise RuntimeError("No candles were returned. Check the token and ticker.")
    return frame


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _window_start(
    settings: FetchConfig, *, since: datetime | None, end: datetime
) -> datetime:
    if since is None:
        return end - timedelta(days=settings.lookback_days)
    return _as_utc(since)


def _candles_to_frame(candles: list) -> CandleFrame:
    rows = [
        {
            "time": pd.Timestamp(c.time),
            "open": float(quotation_to_decimal(c.open)),
            "high": float(quotation_to_decimal(c.high)),
            "low": float(quotation_to_decimal(c.low)),
            "close": float(quotation_to_decimal(c.close)),
            "volume": int(c.volume),
        }
        for c in candles
    ]
    if not rows:
        return CandleFrame.blank()
    frame = pd.DataFrame(rows).sort_values("time").reset_index(drop=True)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return CandleFrame.build(frame)
