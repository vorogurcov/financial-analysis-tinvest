"""Command line entry point for the Tinvest terminal research chat."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

os.environ.setdefault("MPLBACKEND", "Agg")

from dotenv import load_dotenv

from tinvest.common.paths import project_root
from tinvest.db.config import STORE_KINDS
from tinvest.runs.service import RunService
from tinvest.runs.store import runs_dir
from tinvest.runs.store_factory import build_run_store
from tinvest.tui.demo import demo_run_experiment


def load_env() -> None:
    """Load ``src/backend/.env``; the process environment wins."""
    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)


def load_token() -> str | None:
    load_env()
    token = os.getenv("TINVEST_TOKEN", "").strip()
    return token or None


def build_service(
    *,
    demo: bool,
    runs_dir_path: Path | None = None,
    store_kind: str | None = None,
    database_url: str | None = None,
) -> tuple[RunService, Path]:
    """Build the service and the state directory derived from the runs dir.

    ``--runs-dir`` moves chats and settings too: they live in its parent, next
    to the runs, so run references and the feed stay together. Chats and
    settings stay file-backed even when runs move to PostgreSQL.

    ``--demo`` is always file-backed: a synthetic demo must start without a
    server, a DSN or a driver, even on a developer machine that has all three.
    """
    directory = Path(runs_dir_path) if runs_dir_path is not None else runs_dir()
    state_dir = directory.parent
    # Resolve TINVEST_RUN_STORE / TINVEST_RESULTS_DIR from .env as well as
    # from the process environment, including --demo.
    load_env()
    effective_kind = "file" if demo else store_kind
    store = build_run_store(
        kind=effective_kind,
        dsn=database_url,
        runs_dir=directory,
    )
    runners = {"demo": demo_run_experiment}
    if not demo:
        # Keep --demo startup free of matplotlib, the analytics package and the
        # ClickHouse wiring; the decorator is a no-op without the env host.
        from tinvest.clickhouse.wiring import with_analytics_store
        from tinvest.execution import run_experiment

        runners["live"] = with_analytics_store(run_experiment)
    service = RunService(
        store=store,
        runners=runners,
        mode="demo" if demo else "live",
        # A queued live run that outlived a restart has no in-memory token;
        # re-read it from the environment (and .env) when it is advanced.
        token_provider=lambda: load_token() or "",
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
    parser.add_argument(
        "--store",
        dest="store_kind",
        choices=list(STORE_KINDS),
        default=None,
        help="run history backend: auto (default), file or postgres; "
        "--demo always uses file",
    )
    parser.add_argument(
        "--database-url",
        dest="database_url",
        default=None,
        help="PostgreSQL DSN for --store postgres "
        "(default: TINVEST_DATABASE_URL from the environment or .env)",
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

    try:
        service, state_dir = build_service(
            demo=args.demo,
            runs_dir_path=args.runs_dir,
            store_kind=args.store_kind,
            database_url=args.database_url,
        )
    except (RuntimeError, ValueError) as exc:
        print(f"Не удалось настроить хранилище прогонов: {exc}", file=sys.stderr)
        return 2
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
