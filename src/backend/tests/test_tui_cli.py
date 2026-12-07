"""CLI wiring: demo starts light and --runs-dir moves the whole state dir."""

from __future__ import annotations

from pathlib import Path

from tinvest.tui.cli import build_service


def test_demo_service_has_only_demo_runner_and_derives_state(tmp_path: Path) -> None:
    service, state_dir = build_service(demo=True, runs_dir_path=tmp_path / "custom" / "runs")
    assert state_dir == tmp_path / "custom"
    assert set(service._runners) == {"demo"}
    assert service._mode == "demo"


def test_live_service_has_live_and_demo_runners(tmp_path: Path) -> None:
    service, state_dir = build_service(demo=False, runs_dir_path=tmp_path / "state" / "runs")
    assert state_dir == tmp_path / "state"
    assert {"live", "demo"} <= set(service._runners)
    assert service._mode == "live"
