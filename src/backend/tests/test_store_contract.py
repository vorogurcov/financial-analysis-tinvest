"""Behavioural contract shared by every ``RunStore`` implementation.

The file store runs always; the PostgreSQL case is parametrized in and skips
unless ``TINVEST_TEST_DATABASE_URL`` points at a disposable database.
"""

from __future__ import annotations

from datetime import timedelta
import os

import pytest

from tinvest.db.config import normalize_dsn
from tinvest.runs.models import Run, utc_now
from tinvest.runs.store import FileRunStore
from tinvest.runs.store_postgres import PostgresRunStore

TEST_DSN_ENV = "TINVEST_TEST_DATABASE_URL"


def _test_dsn() -> str:
    dsn = os.getenv(TEST_DSN_ENV, "").strip()
    if not dsn:
        pytest.skip(f"set {TEST_DSN_ENV} to run PostgreSQL tests")
    return normalize_dsn(dsn)


def _truncate(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn) as connection:
        connection.execute("DELETE FROM runs")


def _postgres_store() -> PostgresRunStore:
    dsn = _test_dsn()
    store = PostgresRunStore(dsn=dsn)
    # Touch the schema so the cleanup below can run even on a fresh database.
    store.list(limit=0)
    _truncate(dsn)
    return store


@pytest.fixture(
    params=["file", pytest.param("postgres", marks=pytest.mark.postgres)],
)
def store(request, tmp_path):
    if request.param == "file":
        yield FileRunStore(tmp_path)
        return
    postgres = _postgres_store()
    try:
        yield postgres
    finally:
        _truncate(_test_dsn())
        postgres.close()


def make_run(
    run_id: str,
    *,
    experiment: str = "distribution",
    status: str = "done",
    created_at=None,
    **fields,
) -> Run:
    now = created_at or utc_now()
    return Run(
        id=run_id,
        experiment=experiment,
        status=status,
        created_at=now,
        updated_at=now,
        **fields,
    )


def test_save_and_get_roundtrip(store) -> None:
    created = utc_now() - timedelta(hours=1)
    run = make_run(
        "run-1",
        created_at=created,
        status="error",
        mode="demo",
        chat_id="chat-1",
        params={"window": 63, "ratio": float("nan")},
        sample={"lookback_days": 1095},
        summary={"mean": float("nan"), "pairs": 12},
        charts=[{"id": "regimes", "kind": "bar", "values": [1.0, float("inf")]}],
        artifacts=[{"kind": "figure", "path": "figures/a.png"}],
        sample_fingerprint="sha256:abc",
        sample_meta={"fingerprint": "sha256:abc", "n_tickers": 3},
        git_branch="main",
        git_commit="deadbeef",
        git_dirty=True,
        owner_host="host",
        owner_pid=4321,
        message="partial",
        error="boom",
    )
    run.started_at = created + timedelta(minutes=1)
    run.finished_at = created + timedelta(minutes=2)
    run.updated_at = created + timedelta(minutes=2)

    store.save(run)
    loaded = store.get("run-1")

    assert loaded is not None
    assert loaded.id == run.id
    assert loaded.experiment == run.experiment
    assert loaded.status == "error"
    assert loaded.mode == "demo"
    assert loaded.chat_id == "chat-1"
    assert loaded.params == {"window": 63, "ratio": None}
    assert loaded.sample == {"lookback_days": 1095}
    assert loaded.summary == {"mean": None, "pairs": 12}
    assert loaded.charts == [{"id": "regimes", "kind": "bar", "values": [1.0, None]}]
    assert loaded.artifacts == [{"kind": "figure", "path": "figures/a.png"}]
    assert loaded.sample_fingerprint == "sha256:abc"
    assert loaded.sample_meta == {"fingerprint": "sha256:abc", "n_tickers": 3}
    assert loaded.git_branch == "main"
    assert loaded.git_commit == "deadbeef"
    assert loaded.git_dirty is True
    assert loaded.owner_host == "host"
    assert loaded.owner_pid == 4321
    assert loaded.message == "partial"
    assert loaded.error == "boom"
    assert loaded.created_at.tzinfo is not None
    assert loaded.created_at == created
    assert loaded.started_at == run.started_at
    assert loaded.finished_at == run.finished_at


def test_get_missing_returns_none(store) -> None:
    assert store.get("does-not-exist") is None


def test_list_orders_filters_and_paginates(store) -> None:
    base = utc_now() - timedelta(minutes=10)
    store.save(make_run("old", created_at=base - timedelta(days=2)))
    store.save(make_run("new", created_at=base))
    store.save(
        make_run(
            "volume",
            experiment="volume",
            status="error",
            created_at=base - timedelta(days=1),
        )
    )

    assert [run.id for run in store.list()] == ["new", "volume", "old"]
    assert [run.id for run in store.list(experiment="volume")] == ["volume"]
    assert [run.id for run in store.list(status="error")] == ["volume"]
    assert [run.id for run in store.list(experiment="volume", status="done")] == []
    assert [run.id for run in store.list(limit=1, offset=1)] == ["volume"]
    assert [run.id for run in store.list(limit=None)] == ["new", "volume", "old"]
    assert store.list(limit=1, offset=99) == []


def test_equal_timestamps_break_ties_by_id(store) -> None:
    moment = utc_now()
    store.save(make_run("aaa", created_at=moment))
    store.save(make_run("bbb", created_at=moment))

    assert [run.id for run in store.list()] == ["bbb", "aaa"]


def test_save_upserts_existing_row(store) -> None:
    run = make_run("run-1", status="queued", params={"a": 1})
    store.save(run)

    run.status = "done"
    run.summary = {"result": 1}
    run.updated_at = utc_now() + timedelta(seconds=1)
    store.save(run)

    runs = store.list()
    assert [item.id for item in runs] == ["run-1"]
    loaded = store.get("run-1")
    assert loaded is not None
    assert loaded.status == "done"
    assert loaded.summary == {"result": 1}
    assert loaded.params == {"a": 1}


def test_history_is_shared_between_store_instances(store) -> None:
    store.save(make_run("shared"))

    if isinstance(store, FileRunStore):
        other = FileRunStore(store.root)
    else:
        other = PostgresRunStore(dsn=_test_dsn())
    try:
        assert other.get("shared") is not None
    finally:
        if isinstance(other, PostgresRunStore):
            other.close()
