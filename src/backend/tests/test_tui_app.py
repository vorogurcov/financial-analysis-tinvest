"""Headless Textual tests for the transcript-first TUI."""

from __future__ import annotations

import asyncio
from io import StringIO
import json
import time
from pathlib import Path

from rich.console import Console
from textual.widgets import Checkbox, Input, Select

from tinvest.runs.metadata import GitInfo
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore
from tinvest.tui.app import TinvestTui
from tinvest.tui.widgets.composer import Composer
from tinvest.tui.widgets.run_card import RunCard
from tinvest.tui.widgets.search_modal import SearchScreen
from tinvest.tui.widgets.settings_modal import SettingsScreen
from tinvest.tui.widgets.suggestion_list import SuggestionList

TICKERS = [{"ticker": "SBER", "name": "Сбербанк"}]


def fast_runner(**kwargs):
    kwargs["on_phase"]("preparing_sample")
    kwargs["on_phase"]("running")
    return {
        "summary": {"n_tickers": 3, "mean_pair_corr": 0.4},
        "charts": [
            {
                "id": "regimes",
                "title": "Regimes",
                "kind": "bar",
                "categories": ["low", "high"],
                "values": [0.2, 0.5],
            }
        ],
        "message": "ok",
        "sample_meta": {"fingerprint": "sha256:test", "n_tickers": 3},
    }


def slow_runner(**kwargs):
    cancel = kwargs.get("cancel")
    kwargs["on_phase"]("preparing_sample")
    kwargs["on_phase"]("running")
    for _ in range(2000):
        time.sleep(0.002)
        if cancel is not None:
            cancel.check()
    return {"summary": {"slow": True}, "charts": [], "message": None}


def build_app(
    tmp_path: Path,
    *,
    runner=fast_runner,
    demo: bool = False,
    token: str | None = "token",
    state_dir: Path | None = None,
) -> TinvestTui:
    state = state_dir or (tmp_path / "state")
    service = RunService(
        FileRunStore(state / "runs"),
        runners={"live": runner, "demo": runner},
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
    )
    return TinvestTui(
        service=service,
        token=token,
        demo=demo,
        state_dir=state,
        ticker_options=TICKERS,
    )


async def enter(pilot, app: TinvestTui, line: str, *, pause: float = 0.15) -> None:
    composer = app.query_one("#composer", Composer)
    composer.focus()
    composer.value = line
    await pilot.press("enter")
    await pilot.pause(pause)


async def wait_run(pilot, app: TinvestTui, *, timeout: float = 4.0) -> RunCard:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        cards = app.transcript.cards()
        if cards and not app.run_controller.is_active:
            return cards[-1]
    raise AssertionError("run did not finish")


def chat_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "state" / "chats").glob("*.json"))


def card_text(card: RunCard) -> str:
    """Render a card the way the feed does, so chart visibility is observable."""
    output = StringIO()
    Console(file=output, width=110, force_terminal=False, color_system=None).print(
        card._build(100)
    )
    return output.getvalue()


def test_boot_welcome_note_and_palette_disabled(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.1)
            assert app.ENABLE_COMMAND_PALETTE is False
            assert app.chats.current is not None
            assert app.chats.current.name == "main"
            assert len(app.chats.current.entries) == 2
            assert app.query_one("#composer", Composer).has_focus

            await enter(pilot, app, "research note")
            assert app.chats.current.entries[-1].kind == "note"
            assert app.chats.current.entries[-1].text == "research note"

        saved = chat_files(tmp_path)
        assert len(saved) == 1
        payload = json.loads(saved[0].read_text(encoding="utf-8"))
        assert any(entry["kind"] == "note" for entry in payload["entries"])
        assert not list((tmp_path / "state" / "chats").glob("*.tmp"))

    asyncio.run(scenario())


def test_tab_completion_selects_experiment_and_params_show(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            composer = app.query_one("#composer", Composer)
            composer.value = "/vol"
            await pilot.pause(0.05)
            palette = app.query_one("#palette", SuggestionList)
            assert palette.visible
            assert palette.items[0].value == "/volume"
            assert palette.items[0].description

            await pilot.press("tab")
            await pilot.pause(0.05)
            assert composer.value == "/volume "

            composer.value = "/"
            await pilot.pause(0.05)
            await pilot.press("2")
            await pilot.pause(0.05)
            assert composer.value == "/chats "
            composer.value = "/volume "
            await pilot.press("enter")
            await pilot.pause(0.15)
            assert app.chats.current.experiment_id == "volume"
            assert app.chats.current.entries[-1].kind == "experiment"

            await enter(pilot, app, "/params show")
            table = app.chats.current.entries[-1]
            assert table.kind == "table"
            assert any(row[0] == "horizon" for row in table.data["rows"])

            await enter(pilot, app, "/set horizon 10")
            assert app.chats.current.params["horizon"] == 10
            await enter(pilot, app, "/params reset")
            assert app.chats.current.params["horizon"] == 5

            # Enter confirms the highlighted palette row without Tab.
            composer.value = "/corr"
            await pilot.pause(0.05)
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert app.chats.current.experiment_id == "correlation"

    asyncio.run(scenario())


def test_demo_run_renders_card_summary_and_output_modes(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, demo=True, token=None)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            card = await wait_run(pilot, app)
            assert card.run.status == "done"
            assert card.run.mode == "demo"
            assert card.run.experiment == "volume"
            assert card.run.summary["n_tickers"] == 3
            # Every run carries the materialized portfolio snapshot.
            from tinvest.portfolios.models import DEFAULT_PORTFOLIO_TICKERS

            assert card.run.sample["portfolio"]["id"] == "default"
            assert card.run.sample["portfolio"]["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)
            assert card.run.charts
            # Data mode is the default: the card carries charts but hides them.
            assert card._show_charts() is False
            assert "Regimes" not in card_text(card)
            assert "Графики скрыты" in card_text(card)

            await enter(pilot, app, "/settings output charts")
            assert app.settings.output_mode == "charts"
            card = app.transcript.cards()[-1]
            assert card.output_mode == "charts"
            assert card._show_charts()
            assert "Regimes" in card_text(card)

            await enter(pilot, app, "/settings output data")
            assert app.settings.output_mode == "data"
            assert app.transcript.cards()[-1]._show_charts() is False
            assert "Regimes" not in card_text(app.transcript.cards()[-1])

            await enter(pilot, app, "/charts")
            forced = app.transcript.cards()[-1]
            assert forced.force_charts is True
            assert forced._show_charts() is True
            assert "Regimes" in card_text(forced)

            # Data mode wins over an explicitly opened /charts view.
            await enter(pilot, app, "/settings output data")
            hidden = app.transcript.cards()[-1]
            assert hidden.force_charts is False
            assert hidden._show_charts() is False
            assert "Regimes" not in card_text(hidden)

            # ... but /charts can still open them again for this session.
            await enter(pilot, app, "/charts")
            assert app.transcript.cards()[-1]._show_charts() is True
            assert "Regimes" in card_text(app.transcript.cards()[-1])

        payload = json.loads(chat_files(tmp_path)[0].read_text(encoding="utf-8"))
        run_entries = [entry for entry in payload["entries"] if entry["kind"] == "run"]
        assert run_entries and run_entries[-1]["mode"] == "demo"

    asyncio.run(scenario())


def test_stop_and_ctrl_c_cancel_active_run(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner=slow_runner, demo=True, token=None)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            for _ in range(40):
                await pilot.pause(0.05)
                if app.run_controller.is_active:
                    break
            assert app.run_controller.is_active

            await enter(pilot, app, "/stop")
            card = await wait_run(pilot, app)
            assert card.run.status == "canceled"
            assert card.run.error is None
            assert card.run.message == "Отменено пользователем"
            assert card.run.finished_at is not None

            await enter(pilot, app, "/demo volume")
            for _ in range(40):
                await pilot.pause(0.05)
                if app.run_controller.is_active:
                    break
            assert app.run_controller.is_active
            composer = app.query_one("#composer", Composer)
            composer.value = "/stop"  # so Ctrl+C can also clear the input later
            await pilot.press("ctrl+c")
            card = await wait_run(pilot, app)
            assert card.run.status == "canceled"

    asyncio.run(scenario())


def test_search_enter_and_navigation(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "alpha one")
            await enter(pilot, app, "alpha two")

            await enter(pilot, app, "/search alpha", pause=0.2)
            assert isinstance(app.screen, SearchScreen)
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert not isinstance(app.screen, SearchScreen)
            assert app.transcript.has_focus
            hits = [
                child
                for child in app.transcript.children
                if child.has_class("search-hit")
            ]
            assert len(hits) == 1
            first_index = hits[0].entry_index

            await pilot.press("n")
            await pilot.pause(0.2)
            hits = [
                child
                for child in app.transcript.children
                if child.has_class("search-hit")
            ]
            assert len(hits) == 1
            assert hits[0].entry_index != first_index

    asyncio.run(scenario())


def test_chats_create_switch_rename_and_persist(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/new research")
            assert app.chats.current.name == "research"
            await enter(pilot, app, "hello from research")
            assert app.chats.current.entries[-1].text == "hello from research"

            await enter(pilot, app, "/rename research-2")
            assert app.chats.current.name == "research-2"

            await enter(pilot, app, "/chats", pause=0.2)
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.chats.current.name == "main"

            await enter(pilot, app, "/chats", pause=0.2)
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.chats.current.name == "research-2"
            assert any(
                entry.kind == "note" and entry.text == "hello from research"
                for entry in app.chats.current.entries
            )

        # A new process opens the last chat with its feed and context.
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            assert app.chats.current.name == "research-2"
            assert any(
                entry.kind == "note" and entry.text == "hello from research"
                for entry in app.chats.current.entries
            )

    asyncio.run(scenario())


def test_history_open_clone_and_persisted_output_mode(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            card = await wait_run(pilot, app)
            run_id = card.run.id
            await enter(pilot, app, "/settings output charts")

            await enter(pilot, app, "/history", pause=0.2)
            assert type(app.screen).__name__ == "HistoryScreen"
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert any(entry.kind == "run" and entry.run_id == run_id for entry in app.chats.current.entries)

            await enter(pilot, app, f"/clone {run_id[:8]}")
            assert app.chats.current.experiment_id == "volume"

            composer = app.query_one("#composer", Composer)
            composer.value = "/open "
            await pilot.pause(0.1)
            palette = app.query_one("#palette", SuggestionList)
            assert palette.visible
            assert palette.items[0].value == run_id[:8]
            await pilot.press("escape")
            composer.value = ""

        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            assert app.settings.output_mode == "charts"
            assert app.transcript.cards()
            assert app.transcript.cards()[0].output_mode == "charts"
            # A persisted charts mode still shows charts automatically.
            assert "Regimes" in card_text(app.transcript.cards()[0])

    asyncio.run(scenario())


def test_chat_picker_rename_new_and_delete_keys(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/new research")

            await enter(pilot, app, "/chats", pause=0.2)
            await pilot.press("r")
            await pilot.pause(0.1)
            name_input = app.screen.query_one("#chat-name-input", Input)
            name_input.value = "renamed"
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.chats.current.name == "renamed"

            await enter(pilot, app, "/chats", pause=0.2)
            await pilot.press("n")
            await pilot.pause(0.1)
            name_input = app.screen.query_one("#chat-name-input", Input)
            name_input.value = "third"
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.chats.current.name == "third"

            # The old "main" chat is not current, so two `d` presses delete it.
            await enter(pilot, app, "/chats", pause=0.2)
            names = [name.name for name in app.chat_store.list()]
            assert "main" in names
            target = names.index("main")
            for _ in range(target):
                await pilot.press("down")
            await pilot.press("d")
            await pilot.pause(0.1)
            await pilot.press("d")
            await pilot.pause(0.4)
            assert "main" not in [chat.name for chat in app.chat_store.list()]

    asyncio.run(scenario())


def test_data_mode_hides_charts_even_from_old_persisted_flags(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            await wait_run(pilot, app)
            await enter(pilot, app, "/charts")
            assert app.transcript.cards()[-1]._show_charts() is True

        # Simulate a chat written by the previous implementation, where the
        # explicit charts flag was persisted in the entry payload.
        path = chat_files(tmp_path)[0]
        payload = json.loads(path.read_text(encoding="utf-8"))
        for entry in payload["entries"]:
            if entry["kind"] == "run":
                entry["data"] = {"charts": True}
        path.write_text(json.dumps(payload), encoding="utf-8")

        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            assert app.settings.output_mode == "data"
            assert app.transcript.cards()
            card = app.transcript.cards()[0]
            assert card._show_charts() is False
            assert "Regimes" not in card_text(card)
            assert "Графики скрыты" in card_text(card)

    asyncio.run(scenario())


def test_settings_modal_data_mode_clears_explicit_charts(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, demo=True, token=None)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            card = await wait_run(pilot, app)
            assert "Regimes" not in card_text(card)

            # /charts is a session-level override; the Settings modal must win.
            await enter(pilot, app, "/charts")
            assert app.transcript.cards()[-1]._show_charts() is True
            await enter(pilot, app, "/settings", pause=0.2)
            screen = app.screen
            assert isinstance(screen, SettingsScreen)
            screen.query_one("#settings-output", Select).value = "data"
            await pilot.click("#settings-save")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, SettingsScreen)
            assert app.settings.output_mode == "data"
            card = app.transcript.cards()[-1]
            assert card.force_charts is False
            assert card._show_charts() is False
            assert "Regimes" not in card_text(card)
            assert not app._forced_charts

            # The modal can also turn charts back on automatically.
            await enter(pilot, app, "/settings", pause=0.2)
            screen = app.screen
            assert isinstance(screen, SettingsScreen)
            screen.query_one("#settings-output", Select).value = "charts"
            await pilot.click("#settings-save")
            await pilot.pause(0.3)
            assert app.settings.output_mode == "charts"
            card = app.transcript.cards()[-1]
            assert card._show_charts() is True
            assert "Regimes" in card_text(card)

    asyncio.run(scenario())


def test_params_modal_validation_visibility_and_save(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/experiment correlation")
            await enter(pilot, app, "/params", pause=0.2)
            screen = app.screen
            window = screen.query_one("#pf-param-window", Input)
            window.value = "1"
            await pilot.click("#param-save")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ == "ParamFormScreen"
            assert "минимум" in str(screen.query_one("#param-error").render())

            window.value = "63"
            compare = screen.query_one("#pf-param-compare", Checkbox)
            ticker = screen.query_one("#pf-param-ticker", Select)
            assert ticker.display is False
            compare.value = True
            await pilot.pause(0.2)
            assert ticker.display is True
            ticker.value = "SBER"
            await pilot.click("#param-save")
            await pilot.pause(0.3)
            assert type(app.screen).__name__ != "ParamFormScreen"
            assert app.chats.current.params["compare"] is True
            assert app.chats.current.params["ticker"] == "SBER"

            await enter(pilot, app, "/set correlation.ticker gazp")
            assert app.chats.current.params["ticker"] == "GAZP"
            await enter(pilot, app, "/params reset")
            assert app.chats.current.params["compare"] is False
            assert app.chats.current.params["ticker"] == ""

    asyncio.run(scenario())


def test_theme_switch_and_status_card(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/theme light")
            assert app.theme == "textual-light"
            assert app.settings.theme == "light"
            await enter(pilot, app, "/theme status")
            assert app.chats.current.entries[-1].kind == "table"
            await enter(pilot, app, "/theme ansi-dark")
            assert app.theme == "ansi-dark"

    asyncio.run(scenario())


def test_unknown_command_suggests_and_does_not_crash(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/ran")
            entry = app.chats.current.entries[-1]
            assert entry.kind == "error"
            assert "/run" in (entry.text or "")
            await enter(pilot, app, "/doctor")
            assert app.chats.current.entries[-1].kind == "table"

    asyncio.run(scenario())


def test_quit_with_active_run_asks_confirmation(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner=slow_runner, demo=True, token=None)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/demo volume")
            for _ in range(40):
                await pilot.pause(0.05)
                if app.run_controller.is_active:
                    break
            await enter(pilot, app, "/quit", pause=0.2)
            assert type(app.screen).__name__ == "ConfirmScreen"
            await pilot.press("n")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ != "ConfirmScreen"
            assert app.run_controller.is_active
            await enter(pilot, app, "/stop")
            await wait_run(pilot, app)

    asyncio.run(scenario())


def test_80x24_layout_keeps_composer_and_status_visible(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, demo=True, token=None)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.1)
            assert app.size.width == 80 and app.size.height == 24
            composer = app.query_one("#composer", Composer)
            status = app.query_one("#status")
            assert composer.region.height >= 1
            assert status.region.height == 1
            assert app.transcript.size.height > 5

            await enter(pilot, app, "/settings output charts")
            await enter(pilot, app, "/demo distribution")
            card = await wait_run(pilot, app)
            assert card.run.charts
            assert app.transcript.size.height > 5
            assert composer.region.y < status.region.y

            await pilot.resize_terminal(120, 32)
            await pilot.pause(0.1)
            assert app.size.width == 120
            assert app.transcript.cards()
            await pilot.resize_terminal(60, 20)
            await pilot.pause(0.1)
            assert app.size.width == 60
            assert app.transcript.size.height > 3

    asyncio.run(scenario())


def broken_runner(**kwargs):
    return {
        "summary": {"n_tickers": 1},
        "charts": [
            {"id": "broken", "title": "Broken", "kind": "line", "series": "not-a-list"},
            {"id": "unknown", "title": "Unknown", "kind": "mystery", "values": "?"},
        ],
        "message": None,
        "sample_meta": {"fingerprint": "sha256:bad"},
    }


def test_broken_chart_payload_does_not_crash_the_feed(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner=broken_runner, demo=True, token=None)
        async with app.run_test(size=(90, 28)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/settings output charts")
            await enter(pilot, app, "/demo volume")
            card = await wait_run(pilot, app)
            assert card.run.status == "done"
            # The app is still responsive after a renderer failure.
            await enter(pilot, app, "still alive")
            assert app.chats.current.entries[-1].text == "still alive"

    asyncio.run(scenario())


def test_question_mark_opens_help_when_composer_empty(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.1)
            await pilot.press("?")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ == "HelpScreen"
            await pilot.press("escape")
            await pilot.pause(0.2)
            composer = app.query_one("#composer", Composer)
            composer.value = "typing?"
            await pilot.pause(0.05)
            assert composer.value == "typing?"

    asyncio.run(scenario())


def test_ctrl_c_ladder_warns_then_exits(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(0.1)
            await pilot.press("ctrl+c")
            await pilot.pause(0.2)
            assert app._quit_armed_at > 0
            assert app.chats.current.entries[-1].kind == "warn"
            await pilot.press("ctrl+c")
            await pilot.pause(0.2)
            assert app._exit

    asyncio.run(scenario())


def test_doctor_reports_an_unavailable_catalog(tmp_path) -> None:
    """Without ClickHouse the catalog is "unavailable", not "no instruments"."""

    async def scenario() -> None:
        state = tmp_path / "state"
        service = RunService(
            FileRunStore(state / "runs"),
            runners={"live": fast_runner, "demo": fast_runner},
            root=tmp_path,
            git_reader=lambda root: GitInfo("main", "abc", False),
        )
        # No injected ticker_options: the picker must ask ClickHouse, which the
        # autouse fixture leaves unconfigured.
        app = TinvestTui(service=service, token="token", demo=False, state_dir=state)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.1)
            await enter(pilot, app, "/doctor")
            entry = app.chats.current.entries[-1]
            assert entry.kind == "table"
            rows = entry.data["rows"]
            catalog_rows = [row for row in rows if row[0] == "каталог бумаг"]
            assert catalog_rows
            assert "недоступен" in catalog_rows[0][1]
            assert app._tickers() == ()

    asyncio.run(scenario())
