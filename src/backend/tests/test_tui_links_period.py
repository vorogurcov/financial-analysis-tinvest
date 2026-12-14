"""TUI: link entries to owner chat, idempotent backfill, copy path, dates, settings."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from io import StringIO
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from rich.console import Console
from textual.widgets import Input

from tinvest.runs.metadata import GitInfo
from tinvest.runs.models import DONE, Run, utc_now
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore
from tinvest.tui.app import TinvestTui
from tinvest.tui.chats import Chat, ChatController, ChatEntry, ChatStore
from tinvest.tui.widgets.composer import Composer
from tinvest.tui.widgets.param_form import ParamFormScreen
from tinvest.tui.widgets.settings_modal import SettingsScreen
from tinvest.tui.widgets.transcript_entry import LinkEntry

TICKERS = [{"ticker": "SBER", "name": "Сбербанк"}]


def _artifact(path: Path) -> dict:
    return {
        "kind": "real_charts",
        "status": "written",
        "path": str(path),
        "files": ["task1_qq.png", "task1_return_hist.png"],
        "n_files": 2,
    }


def fast_runner(**kwargs):
    kwargs["on_phase"]("running")
    return {
        "summary": {"n_tickers": 3},
        "charts": [],
        "message": None,
        "sample_meta": {"fingerprint": "sha256:test", "n_tickers": 3},
    }


def artifact_runner(charts_dir: Path, gate: threading.Event | None = None, started: threading.Event | None = None):
    def runner(**kwargs):
        kwargs["on_phase"]("running")
        if started is not None:
            started.set()
        if gate is not None:
            gate.wait(timeout=3.0)
        kwargs["on_artifact"](_artifact(charts_dir))
        return {
            "summary": {"n_tickers": 3},
            "charts": [],
            "message": None,
            "sample_meta": {"fingerprint": "sha256:test", "n_tickers": 3},
        }

    return runner


def build_app(
    tmp_path: Path,
    *,
    runner=None,
    state_dir: Path | None = None,
    results_root: Path | None = None,
) -> TinvestTui:
    state = state_dir or (tmp_path / "state")
    service = RunService(
        FileRunStore(state / "runs"),
        runners={"live": runner or fast_runner, "demo": runner or fast_runner},
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
        results_root=results_root or (tmp_path / "results"),
    )
    return TinvestTui(
        service=service,
        token="token",
        demo=False,
        state_dir=state,
        ticker_options=TICKERS,
    )


async def enter(pilot, app: TinvestTui, line: str, *, pause: float = 0.15) -> None:
    composer = app.query_one("#composer", Composer)
    composer.focus()
    composer.value = line
    await pilot.press("enter")
    await pilot.pause(pause)


async def wait_until(pilot, predicate, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        if predicate():
            return
    raise AssertionError("condition did not become true")


def test_link_entry_roundtrip_and_unknown_kind_falls_back_to_info() -> None:
    entry = ChatEntry(
        kind="link",
        ts="2024-01-01T00:00:00+00:00",
        run_id="r1",
        text="Графики сохранены: 2 PNG",
        data={"path": "/tmp/x", "files": ["a.png", "b.png"]},
    )
    assert ChatEntry.from_dict(entry.to_dict()).kind == "link"
    old = ChatEntry.from_dict({"kind": "future_kind", "ts": "x", "text": "hi"})
    assert old.kind == "info"


def test_chat_controller_add_to_and_ensure_link_entry(tmp_path: Path) -> None:
    store = ChatStore(tmp_path / "chats")
    controller = ChatController(store)
    main = controller.create("main")
    other = controller.create("other")
    controller.switch(main.id)
    added = controller.add_to(other.id, ChatEntry(kind="info", ts="t", text="to other"))
    assert added is True
    assert [e.text for e in store.load(other.id).entries] == ["to other"]
    assert controller.add_to("missing", ChatEntry(kind="info", ts="t", text="x")) is False

    now = utc_now()
    run = Run(
        id="run-1",
        experiment="volume",
        status=DONE,
        created_at=now,
        updated_at=now,
        chat_id=main.id,
        artifacts=[
            {"kind": "real_charts", "status": "empty", "path": "/tmp/e", "files": [], "n_files": 0},
            {"kind": "real_charts", "status": "written", "path": "/tmp/x", "files": ["a.png"], "n_files": 1},
        ],
    )
    assert controller.ensure_link_entry(main.id, run) is True
    assert controller.ensure_link_entry(main.id, run) is False  # idempotent
    entries = [e for e in controller.current.entries if e.kind == "link"]
    assert len(entries) == 1
    assert entries[0].run_id == "run-1"
    assert entries[0].text == "Графики сохранены: 1 PNG"
    assert entries[0].data == {"path": "/tmp/x", "files": ["a.png"]}

    error_run = Run(
        id="run-2",
        experiment="volume",
        status=DONE,
        created_at=now,
        updated_at=now,
        chat_id=main.id,
        artifacts=[{"kind": "real_charts", "status": "error", "path": "/tmp/e", "files": []}],
    )
    assert controller.ensure_link_entry(main.id, error_run) is False


def test_link_goes_to_owner_chat_while_another_is_open(tmp_path: Path) -> None:
    async def scenario() -> None:
        charts_dir = tmp_path / "charts"
        gate = threading.Event()
        started = threading.Event()
        runner = artifact_runner(charts_dir, gate, started)
        app = build_app(tmp_path, runner=runner)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            main_id = app.chats.current.id
            await enter(pilot, app, "/run volume")
            assert started.wait(2.0)
            await enter(pilot, app, "/new research", pause=0.3)
            assert app.chats.current.name == "research"
            gate.set()
            await wait_until(pilot, lambda: not app.run_controller.is_active, timeout=5.0)
            await wait_until(
                pilot,
                lambda: any(
                    e.kind == "link" and e.run_id and e.run_id == app.run_controller.last_id
                    for e in (app.chat_store.load(main_id).entries if app.chat_store.load(main_id) else [])
                ),
                timeout=3.0,
            )
            main_chat = app.chat_store.load(main_id)
            assert main_chat is not None
            links = [e for e in main_chat.entries if e.kind == "link"]
            assert len(links) == 1 and links[0].data["path"] == str(charts_dir)
            research_chat = app.chat_store.load(app.chats.current.id)
            assert research_chat is not None
            assert not any(e.kind == "link" for e in research_chat.entries)

            # Switching back rebuilds the transcript and shows the link widget.
            await app._after_chat_open(app.chats.switch(main_id))
            await pilot.pause(0.2)
            assert any(isinstance(child, LinkEntry) for child in app.transcript.children)
            await app._rebuild_transcript()
            await app._rebuild_transcript()
            link_entries = [e for e in app.chats.current.entries if e.kind == "link"]
            assert len(link_entries) == 1

    asyncio.run(scenario())


def test_backfill_link_after_restart_without_watcher(tmp_path: Path) -> None:
    async def scenario() -> None:
        state = tmp_path / "state"
        store = FileRunStore(state / "runs")
        chats = ChatStore(state / "chats")
        now = utc_now()
        run = Run(
            id="offline-run",
            experiment="volume",
            status=DONE,
            created_at=now,
            updated_at=now,
            chat_id="chat-1",
            artifacts=[_artifact(tmp_path / "charts")],
        )
        store.save(run)
        chat = Chat(
            id="chat-1",
            name="restored",
            created_at=now,
            updated_at=now,
            entries=[ChatEntry(kind="run", ts="t", run_id="offline-run", mode="demo")],
        )
        chats.save(chat)
        app = build_app(tmp_path, state_dir=state)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            entries = app.chats.current.entries
            links = [e for e in entries if e.kind == "link" and e.run_id == "offline-run"]
            assert len(links) == 1
            assert any(isinstance(child, LinkEntry) for child in app.transcript.children)

    asyncio.run(scenario())


def test_click_on_link_copies_folder_path_and_shows_toast(tmp_path: Path) -> None:
    async def scenario() -> None:
        charts_dir = tmp_path / "charts"
        charts_dir.mkdir()
        app = build_app(tmp_path, runner=artifact_runner(charts_dir))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/run volume")
            await wait_until(
                pilot,
                lambda: not app.run_controller.is_active
                and any(isinstance(child, LinkEntry) for child in app.transcript.children),
                timeout=5.0,
            )
            widget = next(child for child in app.transcript.children if isinstance(child, LinkEntry))
            stopped: list[bool] = []
            widget.on_click(SimpleNamespace(ctrl=False, stop=lambda: stopped.append(True)))
            await pilot.pause(0.05)
            assert stopped == [True]
            assert app.clipboard == str(charts_dir)
            assert any(
                "Ссылка на папку скопирована" in note.message
                for note in app._notifications
            )

    asyncio.run(scenario())


def test_date_validation_in_set_and_form(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/set sample.start_date 10.01.2024")
            assert app.chats.current.sample["start_date"] == "2024-01-10"
            await enter(pilot, app, "/set sample.end_date 05.01.2024")
            assert app.chats.current.entries[-1].kind == "error"
            assert "Начало" in (app.chats.current.entries[-1].text or "")
            assert app.chats.current.sample.get("end_date") is None
            await enter(pilot, app, "/set sample.end_date 20.01.2024")
            assert app.chats.current.sample["end_date"] == "2024-01-20"
            await enter(pilot, app, "/set sample.start_date garbage")
            assert app.chats.current.entries[-1].kind == "error"

            await enter(pilot, app, "/params show")
            rows = {row[0]: row[1] for row in app.chats.current.entries[-1].data["rows"]}
            assert rows["sample.start_date"] == "2024-01-10"
            assert rows["sample.end_date"] == "2024-01-20"

            await enter(pilot, app, "/params", pause=0.2)
            assert isinstance(app.screen, ParamFormScreen)
            end_input = app.screen.query_one("#pf-sample-end_date", Input)
            assert end_input.placeholder == "ГГГГ-ММ-ДД"
            end_input.value = "05.01.2024"
            await pilot.click("#param-save")
            await pilot.pause(0.2)
            assert isinstance(app.screen, ParamFormScreen)
            error_text = str(app.screen.query_one("#param-error").render())
            assert "Начало" in error_text
            end_input.value = "25.01.2024"
            await pilot.click("#param-save")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, ParamFormScreen)
            assert app.chats.current.sample["start_date"] == "2024-01-10"
            assert app.chats.current.sample["end_date"] == "2024-01-25"

    asyncio.run(scenario())


def test_settings_modes_control_save_charts_and_default_hidden(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause(0.1)
            assert app.settings.output_mode == "data"

            # Default mode: charts stay hidden in the TUI, PNGs are not saved.
            await enter(pilot, app, "/run volume")
            await wait_until(pilot, lambda: not app.run_controller.is_active, timeout=5.0)
            await pilot.pause(0.1)
            run = app.run_controller.get(app.run_controller.last_id)
            assert run is not None and run.save_charts is False
            assert run.session_name == app.chats.current.name

            await enter(pilot, app, "/settings", pause=0.2)
            assert isinstance(app.screen, SettingsScreen)
            # Rows: output, theme. data -> charts -> save.
            await pilot.press("right")
            await pilot.pause(0.2)
            assert app.settings.output_mode == "charts"
            await pilot.press("right")
            await pilot.pause(0.2)
            assert app.settings.output_mode == "save"
            payload = json.loads((tmp_path / "state" / "tui.json").read_text(encoding="utf-8"))
            assert payload["output_mode"] == "save"
            assert "save_real_charts" not in payload
            await pilot.press("escape")
            await pilot.pause(0.2)

            await enter(pilot, app, "/run volume")
            await wait_until(pilot, lambda: not app.run_controller.is_active, timeout=5.0)
            await pilot.pause(0.1)
            run = app.run_controller.get(app.run_controller.last_id)
            assert run is not None and run.save_charts is True
            assert run.session_name == app.chats.current.name

        # Legacy files without the old flag fall back to the hidden default.
        old_state = tmp_path / "old_state"
        old_state.mkdir(parents=True)
        (old_state / "tui.json").write_text(
            json.dumps({"theme": "dark", "output_mode": "data"}),
            encoding="utf-8",
        )
        from tinvest.tui.settings import SettingsStore

        assert SettingsStore(old_state).load().output_mode == "data"

    asyncio.run(scenario())


def test_active_run_card_timer_refreshes_each_poll_tick(tmp_path: Path) -> None:
    async def scenario() -> None:
        gate = threading.Event()
        started = threading.Event()

        def runner(**kwargs):
            kwargs["on_phase"]("preparing_sample")
            started.set()
            gate.wait(timeout=5.0)
            return {"summary": {"n_tickers": 1}, "charts": [], "message": None}

        app = build_app(tmp_path, runner=runner)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/run volume")
            assert started.wait(2.0)
            await wait_until(
                pilot,
                lambda: app.transcript.cards()
                and app.run_controller.active() is not None
                and app.run_controller.active().status == "preparing_sample",
                timeout=4.0,
            )
            card = app.transcript.cards()[-1]
            active = app.run_controller.active()
            assert active is not None
            old_start = utc_now() - timedelta(seconds=65)
            active.started_at = old_start
            card.run.started_at = old_start

            def rendered() -> str:
                out = StringIO()
                Console(file=out, width=100, force_terminal=False, color_system=None).print(
                    card.content
                )
                return out.getvalue()

            before = rendered()
            assert "00:00" in before
            app._poll_tick()
            await pilot.pause(0.05)
            after = rendered()
            assert "01:05" in after
            assert after != before

            gate.set()
            await wait_until(pilot, lambda: not app.run_controller.is_active, timeout=5.0)

    asyncio.run(scenario())
