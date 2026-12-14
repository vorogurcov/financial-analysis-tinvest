"""Shared test configuration.

The suite must never depend on a PostgreSQL or ClickHouse server and must never
wander into a developer's real database by accident. The autouse fixture forces
the file store and hides every DSN/ClickHouse variable; PostgreSQL tests read
their own dedicated ``TINVEST_TEST_DATABASE_URL`` and ClickHouse tests their
``TINVEST_TEST_CLICKHOUSE_*``, skipping when absent.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import numpy as np
import pandas as pd
import pytest

_CLICKHOUSE_ENV = (
    "TINVEST_CLICKHOUSE_HOST",
    "TINVEST_CLICKHOUSE_PORT",
    "TINVEST_CLICKHOUSE_USER",
    "TINVEST_CLICKHOUSE_PASSWORD",
    "TINVEST_CLICKHOUSE_DB",
    "TINVEST_CLICKHOUSE_SECURE",
    "TINVEST_CLICKHOUSE_REQUIRED",
    "TINVEST_CLICKHOUSE_CONNECT_TIMEOUT",
    "TINVEST_CLICKHOUSE_READ_TIMEOUT",
)


@pytest.fixture(autouse=True)
def _isolate_run_store_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "file")
    monkeypatch.delenv("TINVEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("TINVEST_DB_DSN", raising=False)
    monkeypatch.delenv("TINVEST_OWNER_HOST", raising=False)
    for name in _CLICKHOUSE_ENV:
        monkeypatch.delenv(name, raising=False)
    # Never let a developer's local .env turn the suite into a database test.
    for module in (
        "tinvest.db.config",
        "tinvest.runs.store",
        "tinvest.tui.cli",
        "tinvest.clickhouse.config",
        "tinvest.api.app",
    ):
        monkeypatch.setattr(f"{module}.load_dotenv", lambda *args, **kwargs: None)
    yield


@pytest.fixture
def make_bundle() -> Callable[..., object]:
    """Build a small, schema-valid ``SampleBundle`` on demand.

    ``close_shift`` changes the content (and therefore ``sample_id``) without
    changing the row count; ``naive_times`` builds the same sample with a naive
    time axis.
    """
    from tinvest.execution.sample import SampleBundle, SampleKey
    from tinvest.research.panel import MarketFrame, PanelFrame
    from tinvest.research.universe import UniverseFrame

    def factory(
        *,
        seed: int = 0,
        n_days: int = 12,
        close_shift: float = 0.0,
        naive_times: bool = False,
    ) -> SampleBundle:
        times = pd.date_range("2024-01-01", periods=n_days, freq="D", tz="UTC")
        if naive_times:
            times = times.tz_localize(None)
        rows: list[dict[str, object]] = []
        for offset, ticker in enumerate(("AAA", "BBB", "CCC")):
            for day, stamp in enumerate(times):
                close = 100.0 + offset + day + close_shift + float(seed)
                rows.append(
                    {
                        "ticker": ticker,
                        "time": stamp,
                        "open": close - 0.5,
                        "high": close + 1.0,
                        "low": close - 1.0,
                        "close": close,
                        "volume": 1000 + day,
                        "lot": 10,
                        "sector": "Tech",
                        "share_type": "1",
                        "log_return": np.nan if day == 0 else 0.01 * (offset + 1),
                    }
                )
        panel = pd.DataFrame(rows)
        panel["log_return"] = panel["log_return"].astype("float64")

        market_rows: list[dict[str, object]] = []
        for stamp in times:
            values = panel.loc[panel["time"] == stamp, "log_return"].dropna()
            market_rows.append(
                {
                    "time": stamp,
                    "market_return": float(values.mean()) if len(values) else 0.0,
                    "n_names": int(len(values)),
                }
            )
        market = pd.DataFrame(market_rows)
        market["market_return"] = market["market_return"].astype("float64")
        market["n_names"] = market["n_names"].astype("int64")

        return SampleBundle(
            key=SampleKey(
                as_of=date(2024, 1, 1),
                min_bars=0,
                return_jump=0.5,
                refresh=False,
                tickers=("AAA", "BBB", "CCC"),
                start=date(2024, 1, 1),
                end=date(2024, 1, 12),
            ),
            universe=UniverseFrame.blank(),
            panel=PanelFrame.build(panel),
            market=MarketFrame.build(market),
        )

    return factory
