"""catalog_content_id: stable across row order, sensitive to real changes."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd

from tinvest.clickhouse.identity import (
    CATALOG_COLUMNS,
    CATALOG_CONTENT_SCHEMA,
    catalog_content_id,
)
from tinvest.research.universe import UniverseFrame


def _rows() -> list[dict[str, object]]:
    return [
        {
            "ticker": ticker,
            "figi": f"FIGI_{ticker}",
            "name": f"Name {ticker}",
            "class_code": "TQBR",
            "currency": "rub",
            "country_of_risk": "RU",
            "lot": 10 if ticker == "AAA" else 20,
            "sector": "energy",
            "share_type": "common",
            "issue_size": 1_000,
            "nominal": 1.5,
            "div_yield_flag": True,
            "liquidity_flag": False,
            "short_enabled_flag": True,
            "ipo_date": datetime(2010, 1, 1, tzinfo=timezone.utc),
            "included": ticker == "AAA",
            "exclude_reason": "" if ticker == "AAA" else "too_few_bars",
        }
        for ticker in ("AAA", "BBB")
    ]


def _catalog(rows: list[dict[str, object]] | None = None) -> UniverseFrame:
    frame = pd.DataFrame(rows if rows is not None else _rows())
    frame["ipo_date"] = pd.to_datetime(frame["ipo_date"], utc=True)
    frame["lot"] = frame["lot"].astype("int64")
    frame["issue_size"] = frame["issue_size"].astype("int64")
    frame["nominal"] = frame["nominal"].astype("float64")
    for flag in ("div_yield_flag", "liquidity_flag", "short_enabled_flag", "included"):
        frame[flag] = frame[flag].astype(bool)
    return UniverseFrame.build(frame)


def test_catalog_id_is_stable_across_row_order() -> None:
    first = _catalog()
    second = _catalog(list(reversed(_rows())))
    assert catalog_content_id(first) == catalog_content_id(second)


def test_catalog_id_ignores_naive_versus_aware_timestamps() -> None:
    rows = _rows()
    naive = _catalog([dict(row, ipo_date=row["ipo_date"].replace(tzinfo=None)) for row in rows])
    assert catalog_content_id(naive) == catalog_content_id(_catalog(rows))


def test_catalog_id_is_sensitive_to_included() -> None:
    rows = _rows()
    changed = [dict(row) for row in rows]
    changed[0]["included"] = False
    assert catalog_content_id(_catalog(changed)) != catalog_content_id(_catalog(rows))


def test_catalog_id_is_sensitive_to_lot() -> None:
    rows = _rows()
    changed = [dict(row) for row in rows]
    changed[0]["lot"] = 99
    assert catalog_content_id(_catalog(changed)) != catalog_content_id(_catalog(rows))


def test_catalog_id_is_sensitive_to_ipo_date() -> None:
    rows = _rows()
    changed = [dict(row) for row in rows]
    changed[0]["ipo_date"] = datetime(2020, 5, 5, tzinfo=timezone.utc)
    assert catalog_content_id(_catalog(changed)) != catalog_content_id(_catalog(rows))


def test_catalog_id_has_the_documented_shape() -> None:
    catalog_id = catalog_content_id(_catalog())
    assert catalog_id.startswith("sha256:")
    assert len(catalog_id) == len("sha256:") + 32
    assert CATALOG_CONTENT_SCHEMA == 1


def test_catalog_columns_cover_the_frame() -> None:
    assert list(CATALOG_COLUMNS) == list(UniverseFrame.__annotations__)


def test_catalog_id_of_an_empty_catalog_is_stable() -> None:
    first = catalog_content_id(UniverseFrame.blank())
    second = catalog_content_id(UniverseFrame.blank())
    assert first == second
    assert first.startswith("sha256:")


def test_catalog_id_ignores_the_index() -> None:
    catalog = _catalog()
    shifted = catalog.set_index(pd.Index([100, 200]))
    assert catalog_content_id(catalog) == catalog_content_id(shifted)
