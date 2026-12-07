"""Command line entry point for the Textual workbench."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from tinvest.common.paths import project_root
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore
from tinvest.tui.demo import demo_run_experiment


def load_token() -> str | None:
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    token = os.getenv("TINVEST_TOKEN", "").strip()
    return token or None


def build_service(*, demo: bool, runs_dir: Path | None = None) -> RunService:
    if runs_dir is None:
        root = project_root() / "data" / "state"
        runs_dir = root / ("runs-demo" if demo else "runs")
    store = FileRunStore(runs_dir)
    if demo:
        runner = demo_run_experiment
    else:
        # Keep --demo startup free of matplotlib/analytics imports.
        from tinvest.execution import run_experiment

        runner = run_experiment
    return RunService(store=store, runner=runner)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tinvest-tui",
        description="Terminal research workbench for Tinvest experiments.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="run on synthetic data; no token, network or candle cache",
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=None,
        help="directory for run history (default: data/state/runs)",
    )
    args = parser.parse_args(argv)

    try:
        from tinvest.tui.app import TinvestTui
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on install
        if exc.name and exc.name.startswith("textual"):
            print(
                "Textual не установлен. Установите TUI-зависимости:\n"
                "  cd src/backend && uv sync --extra tui",
                file=sys.stderr,
            )
            return 2
        raise

    service = build_service(demo=args.demo, runs_dir=args.runs_dir)
    token = None if args.demo else load_token()
    app = TinvestTui(service=service, token=token, demo=args.demo)
    app.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
