"""Content identity: stable across row order, sensitive to real changes."""

from __future__ import annotations

from datetime import date
import re
from typing import Any

import numpy as np
import pandas as pd

from tinvest.clickhouse.identity import CONTENT_SCHEMA, sample_content_id
from tinvest.execution.sample import SampleBundle


def _replace(bundle: SampleBundle, **changes: Any) -> SampleBundle:
    data = {
        "key": bundle.key,
        "universe": bundle.universe,
        "panel": bundle.panel,
        "market": bundle.market,
        **changes,
    }
    return SampleBundle(**data)


def _rebuild(bundle: SampleBundle, frame: pd.DataFrame) -> SampleBundle:
    from tinvest.research.panel import PanelFrame

    return _replace(bundle, panel=PanelFrame.build(frame))


def test_sample_id_format(make_bundle) -> None:
    sample_id = sample_content_id(make_bundle())
    assert re.fullmatch(r"sha256:[0-9a-f]{32}", sample_id)
    assert CONTENT_SCHEMA == 1


def test_same_content_gives_the_same_id(make_bundle) -> None:
    first = make_bundle()
    second = make_bundle()
    assert sample_content_id(first) == sample_content_id(second)


def test_row_order_and_index_do_not_matter(make_bundle) -> None:
    bundle = make_bundle()
    shuffled = pd.DataFrame(bundle.panel).sample(frac=1.0, random_state=7)
    assert not shuffled.index.equals(pd.DataFrame(bundle.panel).index)
    assert sample_content_id(_rebuild(bundle, shuffled)) == sample_content_id(bundle)


def test_naive_and_aware_timestamps_give_the_same_id(make_bundle) -> None:
    aware = make_bundle()
    naive = make_bundle(naive_times=True)
    assert str(pd.DataFrame(aware.panel)["time"].dtype).endswith("UTC]")
    assert "UTC" not in str(pd.DataFrame(naive.panel)["time"].dtype)
    assert sample_content_id(naive) == sample_content_id(aware)


def test_changed_close_changes_the_id(make_bundle) -> None:
    bundle = make_bundle()
    frame = pd.DataFrame(bundle.panel).copy()
    frame.loc[frame.index[2], "close"] = float(frame.loc[frame.index[2], "close"]) + 1.0
    assert sample_content_id(_rebuild(bundle, frame)) != sample_content_id(bundle)


def test_changed_log_return_changes_the_id(make_bundle) -> None:
    bundle = make_bundle()
    frame = pd.DataFrame(bundle.panel).copy()
    target = frame.index[1]
    frame.loc[target, "log_return"] = float(frame.loc[target, "log_return"]) + 0.5
    assert sample_content_id(_rebuild(bundle, frame)) != sample_content_id(bundle)


def test_dropped_returns_are_part_of_the_identity(make_bundle) -> None:
    bundle = make_bundle()
    frame = pd.DataFrame(bundle.panel).copy()
    frame.loc[frame.index[1], "log_return"] = np.nan
    assert sample_content_id(_rebuild(bundle, frame)) != sample_content_id(bundle)


def test_changed_market_changes_the_id(make_bundle) -> None:
    from tinvest.research.panel import MarketFrame

    bundle = make_bundle()
    market = pd.DataFrame(bundle.market).copy()
    market.loc[market.index[3], "market_return"] = 0.42
    changed = _replace(bundle, market=MarketFrame.build(market))
    assert sample_content_id(changed) != sample_content_id(bundle)


def test_return_jump_is_not_part_of_the_identity(make_bundle) -> None:
    bundle = make_bundle()
    # Only key.return_jump differs; the panel/market bytes are identical.
    from tinvest.execution.sample import SampleKey

    other_key = SampleKey(
        as_of=date(2024, 1, 1),
        min_bars=0,
        return_jump=0.9,
        refresh=False,
        tickers=("AAA",),
        start=date(2024, 1, 1),
        end=date(2024, 1, 31),
    )
    assert sample_content_id(_replace(bundle, key=other_key)) == sample_content_id(bundle)
