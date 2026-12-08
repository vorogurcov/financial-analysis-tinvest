"""CLI wiring: demo starts light and --runs-dir moves the whole state dir."""

from __future__ import annotations

from pathlib import Path

from tinvest.runs.store import FileRunStore
from tinvest.runs.store_postgres import PostgresRunStore
from tinvest.tui.cli import build_service

DSN = "postgresql://tinvest:secret@localhost:5432/tinvest"


def test_demo_service_has_only_demo_runner_and_derives_state(tmp_path: Path) -> None:
    service, state_dir = build_service(demo=True, runs_dir_path=tmp_path / "custom" / "runs")
    assert state_dir == tmp_path / "custom"
    assert set(service._runners) == {"demo"}
    assert service._mode == "demo"
    assert isinstance(service.store, FileRunStore)


def test_live_service_has_live_and_demo_runners(tmp_path: Path) -> None:
    service, state_dir = build_service(demo=False, runs_dir_path=tmp_path / "state" / "runs")
    assert state_dir == tmp_path / "state"
    assert {"live", "demo"} <= set(service._runners)
    assert service._mode == "live"
    # Without a DSN the live TUI stays on the file store.
    assert isinstance(service.store, FileRunStore)


def test_demo_ignores_a_configured_database(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "postgres")
    monkeypatch.setenv("TINVEST_DATABASE_URL", DSN)

    service, _ = build_service(demo=True, runs_dir_path=tmp_path / "runs")

    assert isinstance(service.store, FileRunStore)


def test_store_flag_selects_postgres_without_connecting(tmp_path: Path) -> None:
    service, _ = build_service(
        demo=False,
        runs_dir_path=tmp_path / "runs",
        store_kind="postgres",
        database_url=DSN,
    )
    try:
        assert isinstance(service.store, PostgresRunStore)
    finally:
        service.store.close()


def test_live_service_uses_postgres_from_the_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TINVEST_RUN_STORE", "auto")
    monkeypatch.setenv("TINVEST_DATABASE_URL", DSN)

    service, _ = build_service(demo=False, runs_dir_path=tmp_path / "runs")
    try:
        assert isinstance(service.store, PostgresRunStore)
    finally:
        service.store.close()
