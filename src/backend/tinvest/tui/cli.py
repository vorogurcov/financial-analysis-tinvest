"""Command line entry point for the Tinvest terminal research chat."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from dotenv import load_dotenv

from tinvest.common.paths import project_root
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore, runs_dir
from tinvest.tui.demo import demo_run_experiment


def load_token() -> str | None:
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)
    token = os.getenv("TINVEST_TOKEN", "").strip()
    return token or None


def build_service(
    *,
    demo: bool,
    runs_dir_path: Path | None = None,
) -> tuple[RunService, Path]:
    """Build the service and the state directory derived from the runs dir.

    ``--runs-dir`` moves chats and settings too: they live in its parent, next
    to the runs, so run references and the feed stay together.
    """
    directory = Path(runs_dir_path) if runs_dir_path is not None else runs_dir()
    state_dir = directory.parent
    store = FileRunStore(directory)
    runners = {"demo": demo_run_experiment}
    if not demo:
        # Keep --demo startup free of matplotlib and the analytics package.
        from tinvest.execution import run_experiment

        runners["live"] = run_experiment
    service = RunService(
        store=store,
        runners=runners,
        mode="demo" if demo else "live",
    )
    return service, state_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tinvest-tui",
        description="Terminal research chat for Tinvest experiments.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="default to synthetic data; no token, network or candle cache",
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=None,
        help="directory for run history (default: data/state/runs); "
        "chats and settings are stored in its parent",
    )
    parser.add_argument(
        "--chat",
        default=None,
        help="open this chat id instead of the last one",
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

    service, state_dir = build_service(demo=args.demo, runs_dir_path=args.runs_dir)
    token = None if args.demo else load_token()
    app = TinvestTui(
        service=service,
        token=token,
        demo=args.demo,
        state_dir=state_dir,
        chat_id=args.chat,
    )
    app.run(mouse=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
