"""Publication: disabled mode, normalization and the commit order."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from tinvest.clickhouse import publish as publish_module
from tinvest.clickhouse.errors import (
    ClickHouseStoreError,
    ClickHouseUnavailable,
)
from tinvest.clickhouse.identity import sample_content_id
from tinvest.common.cancel import RunCancelled
from tinvest.research.panel import MarketFrame, PanelFrame


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def insert_df(self, table: str, frame: pd.DataFrame) -> None:
        self.calls.append(("insert_df", table))

    def insert(
        self,
        table: str,
        rows: list[list[Any]],
        column_names: list[str] | None = None,
    ) -> None:
        self.calls.append(("insert", table, rows, column_names))


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "clickhouse")


def _fake_client(monkeypatch: pytest.MonkeyPatch, published: bool = False) -> FakeClient:
    client = FakeClient()
    monkeypatch.setattr(publish_module, "get_client", lambda: client)
    monkeypatch.setattr(publish_module, "ensure_schema", lambda client: [])
    monkeypatch.setattr(
        publish_module,
        "is_published",
        lambda sample_id, *, client: published,
    )
    return client


def test_disabled_store_is_a_silent_noop(make_bundle, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("the driver must not be touched")

    monkeypatch.setattr(publish_module, "get_client", fail)
    assert publish_module.publish_sample(make_bundle()) == []


def test_empty_panel_is_not_published(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)

    def fail(*args, **kwargs):
        raise AssertionError("an empty panel must not open a connection")

    monkeypatch.setattr(publish_module, "get_client", fail)
    bundle = make_bundle()
    bundle.panel = PanelFrame.blank()
    bundle.market = MarketFrame.blank()
    assert publish_module.publish_sample(bundle) == []


def test_already_published_sample_is_skipped(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    client = _fake_client(monkeypatch, published=True)

    assert publish_module.publish_sample(make_bundle()) == []
    assert client.calls == []


def test_force_rewrites_a_published_sample(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    client = _fake_client(monkeypatch, published=True)

    artifacts = publish_module.publish_sample(make_bundle(), force=True)

    assert [artifact["table"] for artifact in artifacts] == [
        "panel_daily",
        "market_daily",
        "sample_publications",
    ]
    assert [call[1] for call in client.calls] == [
        "panel_daily",
        "market_daily",
        "sample_publications",
    ]


def test_commit_order_and_artifacts(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    bundle = make_bundle()
    client = _fake_client(monkeypatch)

    artifacts = publish_module.publish_sample(bundle)

    assert [call[1] for call in client.calls] == [
        "panel_daily",
        "market_daily",
        "sample_publications",
    ]
    sample_id = sample_content_id(bundle)
    assert artifacts[0] == {
        "kind": "clickhouse",
        "table": "panel_daily",
        "rows": len(bundle.panel),
        "sample_id": sample_id,
        "status": "written",
    }
    assert artifacts[1]["rows"] == len(bundle.market)
    assert artifacts[2] == {
        "kind": "clickhouse",
        "table": "sample_publications",
        "rows": 1,
        "sample_id": sample_id,
        "status": "written",
    }
    registry = client.calls[2]
    assert registry[1] == "sample_publications"
    assert registry[2][0][0] == sample_id
    assert registry[2][0][1].startswith("sha256:")
    assert registry[2][0][2] == 0.5
    assert registry[2][0][7] == 1
    column_names = registry[3]
    assert column_names[0] == "sample_id"
    assert "panel_start" in column_names
    assert "published_by" in column_names


def test_market_can_be_empty_but_the_registry_row_is_written(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    bundle = make_bundle()
    bundle.market = MarketFrame.blank()
    client = _fake_client(monkeypatch)

    artifacts = publish_module.publish_sample(bundle)

    assert [call[1] for call in client.calls] == ["panel_daily", "sample_publications"]
    assert artifacts[1]["table"] == "market_daily"
    assert artifacts[1]["rows"] == 0


def test_unavailable_client_is_reset_and_reraised(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    resets: list[int] = []

    def unavailable():
        raise ClickHouseUnavailable("server is down")

    monkeypatch.setattr(publish_module, "get_client", unavailable)
    monkeypatch.setattr(publish_module, "reset_client", lambda: resets.append(1))

    with pytest.raises(ClickHouseUnavailable):
        publish_module.publish_sample(make_bundle())
    assert resets == [1]


def test_unexpected_driver_error_becomes_a_store_error(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)

    class BrokenClient(FakeClient):
        def insert_df(self, table: str, frame: pd.DataFrame) -> None:
            raise ValueError("conversion exploded")

    monkeypatch.setattr(publish_module, "get_client", lambda: BrokenClient())
    monkeypatch.setattr(publish_module, "ensure_schema", lambda client: [])
    monkeypatch.setattr(
        publish_module, "is_published", lambda sample_id, *, client: False
    )

    with pytest.raises(ClickHouseStoreError, match="conversion exploded"):
        publish_module.publish_sample(make_bundle())


def test_cancellation_is_not_wrapped(make_bundle, monkeypatch) -> None:
    _enable(monkeypatch)
    _fake_client(monkeypatch)

    def cancelled() -> None:
        raise RunCancelled("stopped")

    monkeypatch.setattr(publish_module, "check_cancel", cancelled)

    with pytest.raises(RunCancelled):
        publish_module.publish_sample(make_bundle())


def test_panel_normalization(make_bundle) -> None:
    bundle = make_bundle()
    rows = publish_module._panel_rows(pd.DataFrame(bundle.panel), sample_id="sha256:abc")

    assert rows.columns[0] == "sample_id"
    assert rows["sample_id"].eq("sha256:abc").all()
    assert rows["log_return"].dtype == object
    assert rows["log_return"].iloc[0] is None
    assert np.isfinite(float(rows["log_return"].iloc[1]))
    assert str(rows["time"].dtype).endswith("UTC]")
    assert rows["volume"].dtype == "int64"
    assert rows["lot"].dtype == "int32"
    for column in ("ticker", "sector", "share_type"):
        assert rows[column].map(lambda value: isinstance(value, str)).all()


def test_non_finite_price_is_an_error(make_bundle) -> None:
    panel = pd.DataFrame(make_bundle().panel).copy()
    panel.loc[panel.index[0], "close"] = np.nan
    with pytest.raises(ClickHouseStoreError, match="close"):
        publish_module._panel_rows(panel, sample_id="sha256:abc")


def test_market_normalization(make_bundle) -> None:
    rows = publish_module._market_rows(
        pd.DataFrame(make_bundle().market), sample_id="sha256:abc"
    )
    assert rows.columns[0] == "sample_id"
    assert rows["n_names"].dtype == "int32"
    assert str(rows["time"].dtype).endswith("UTC]")
