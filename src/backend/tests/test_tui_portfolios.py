"""Portfolios in the terminal: boot, switching, protection, CRUD and persistence."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from rich.text import Text
from textual.widgets import Input, TextArea

from tinvest.portfolios.models import DEFAULT_PORTFOLIO_ID, DEFAULT_PORTFOLIO_TICKERS
from tinvest.runs.metadata import GitInfo
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore
from tinvest.tui.app import TinvestTui
from tinvest.tui.widgets.composer import Composer
from tinvest.tui.widgets.log_modal import LogLine, line_style, render_line
from tinvest.tui.widgets.portfolio_form import PortfolioFormScreen
from tinvest.tui.widgets.portfolio_picker import PortfolioPicker
from tinvest.tui.widgets.run_card import RunCard
from tinvest.tui.widgets.status_line import StatusLine

TICKERS = [{"ticker": "SBER", "name": "Сбербанк"}]


def runner_into(sink: dict, *, message: str | None = None):
    """A fake runner that records the sample it was started with."""

    def run(**kwargs):
        kwargs["on_phase"]("preparing_sample")
        kwargs["on_phase"]("running")
        sample = dict(kwargs.get("sample") or {})
        sink["sample"] = sample
        portfolio = sample.get("portfolio") or {}
        count = len(portfolio.get("tickers") or [])
        return {
            "summary": {"n_tickers": count},
            "charts": [],
            "message": message,
            "sample_meta": {"fingerprint": "sha256:test", "n_tickers": count},
        }

    return run


def build_app(
    tmp_path: Path,
    runner,
    *,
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
        token="token",
        demo=False,
        state_dir=state,
        ticker_options=TICKERS,
    )


def default_file(tmp_path: Path) -> Path:
    return tmp_path / "state" / "portfolios" / "default.json"


def feed_text(app: TinvestTui) -> str:
    return "\n".join(str(entry.text or "") for entry in app.chats.current.entries)


def last_table(app: TinvestTui) -> dict:
    for entry in reversed(app.chats.current.entries):
        if entry.kind == "table" and entry.data:
            return entry.data
    raise AssertionError("no table in the feed")


async def enter(pilot, app: TinvestTui, line: str, *, pause: float = 0.15) -> None:
    composer = app.query_one("#composer", Composer)
    composer.focus()
    composer.value = line
    await pilot.press("enter")
    await pilot.pause(pause)


async def wait_run(pilot, app: TinvestTui, *, timeout: float = 4.0) -> RunCard:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        cards = app.transcript.cards()
        if cards and not app.run_controller.is_active:
            return cards[-1]
    raise AssertionError("run did not finish")


def portfolio_id(app: TinvestTui, name: str) -> str:
    portfolio = app.portfolios.find(name)
    assert portfolio is not None, f"portfolio {name!r} is missing"
    return portfolio.id


# ----------------------------------------------------------------------
# boot


def test_boot_creates_the_default_portfolio(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            payload = json.loads(default_file(tmp_path).read_text(encoding="utf-8"))
            assert payload["id"] == DEFAULT_PORTFOLIO_ID
            assert payload["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)
            assert len(payload["tickers"]) == 15
            assert "портфель: default" in app.query_one("#status", StatusLine).content
            await enter(pilot, app, "/portfolio")
            table = last_table(app)
            assert table["title"] == "Портфель «default»"
            rows = dict(table["rows"])
            assert rows["тикеров"] == "15"
            assert rows["защита"].startswith("default")

    asyncio.run(scenario())


def test_run_without_setup_uses_the_default_portfolio(tmp_path) -> None:
    sink: dict = {}

    async def scenario() -> None:
        app = build_app(tmp_path, runner_into(sink))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/run")
            await wait_run(pilot, app)
            assert sink["sample"]["portfolio"]["id"] == DEFAULT_PORTFOLIO_ID
            assert sink["sample"]["portfolio"]["tickers"] == list(DEFAULT_PORTFOLIO_TICKERS)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# creation and switching


def test_new_portfolio_switches_and_the_next_run_uses_it(tmp_path) -> None:
    sink: dict = {}

    async def scenario() -> None:
        app = build_app(tmp_path, runner_into(sink))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            portfolio = app.portfolios.find("my")
            assert portfolio is not None
            assert portfolio.tickers == ("SBER", "GAZP")
            assert app.chats.current.portfolio_id == portfolio.id
            assert "Создан портфель «my»" in feed_text(app)
            assert "портфель: my" in app.query_one("#status", StatusLine).content

            await enter(pilot, app, "/demo")
            await wait_run(pilot, app)
            assert sink["sample"]["portfolio"]["tickers"] == ["SBER", "GAZP"]
            assert sink["sample"]["portfolio"]["name"] == "my"

    asyncio.run(scenario())


def test_portfolio_quick_switch_by_name_and_by_picker(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new one SBER", pause=0.3)
            await enter(pilot, app, "/portfolio use default", pause=0.3)
            assert app.chats.current.portfolio_id == DEFAULT_PORTFOLIO_ID

            await enter(pilot, app, "/portfolio one", pause=0.3)
            assert app.chats.current.portfolio_id == portfolio_id(app, "one")

            # The picker switches too: it opens with the active row highlighted.
            await enter(pilot, app, "/portfolios", pause=0.2)
            assert isinstance(app.screen, PortfolioPicker)
            await pilot.press("up")
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.chats.current.portfolio_id == DEFAULT_PORTFOLIO_ID

    asyncio.run(scenario())


def test_unknown_portfolio_is_reported(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio use missing", pause=0.2)
            assert "Портфель не найден: missing" in feed_text(app)
            await enter(pilot, app, "/portfolio missing", pause=0.2)
            assert "Портфель не найден: missing" in feed_text(app)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# picker and form


def test_picker_creates_a_portfolio_through_the_form(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolios", pause=0.2)
            await pilot.press("n")
            await pilot.pause(0.1)
            app.screen.query_one("#portfolio-name-input", Input).value = "third"
            await pilot.press("enter")
            await pilot.pause(0.4)

            assert isinstance(app.screen, PortfolioFormScreen)
            form = app.screen
            form.query_one("#pf-name", Input).value = "third"
            form.query_one("#pf-tickers", TextArea).text = "sber, gazp lkoh"
            await pilot.pause(0.1)
            await pilot.click("#pf-save")
            await pilot.pause(0.4)

            portfolio = app.portfolios.find("third")
            assert portfolio is not None
            assert portfolio.tickers == ("SBER", "GAZP", "LKOH")
            assert app.chats.current.portfolio_id == portfolio.id

    asyncio.run(scenario())


def test_form_rejects_an_empty_composition(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new", pause=0.3)
            assert isinstance(app.screen, PortfolioFormScreen)
            form = app.screen
            form.query_one("#pf-name", Input).value = "empty"
            form.query_one("#pf-tickers", TextArea).text = ""
            await pilot.click("#pf-save")
            await pilot.pause(0.2)
            assert "Портфель не может быть пустым" in str(
                form.query_one("#pf-error").content
            )
            assert isinstance(app.screen, PortfolioFormScreen)
            assert app.portfolios.find("empty") is None

    asyncio.run(scenario())


def test_picker_protects_default_and_the_active_portfolio(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolios", pause=0.2)
            # Default is highlighted first and refuses deletion.
            await pilot.press("d")
            await pilot.pause(0.1)
            assert "защищён" in str(app.screen.query_one("#portfolios-hint").content)
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert app.portfolios.find("default") is not None

            await enter(pilot, app, "/portfolio new one SBER", pause=0.3)
            await enter(pilot, app, "/portfolio new two GAZP", pause=0.3)
            await enter(pilot, app, "/portfolios", pause=0.2)
            # Two is active, so deleting it is refused.
            await pilot.press("d")
            await pilot.pause(0.1)
            assert "активный" in str(app.screen.query_one("#portfolios-hint").content)
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert app.portfolios.find("two") is not None

            # Move to "one" (below the active row) and delete it with a double d.
            await enter(pilot, app, "/portfolios", pause=0.2)
            await pilot.press("down")
            await pilot.press("d")
            await pilot.pause(0.1)
            await pilot.press("d")
            await pilot.pause(0.4)
            assert app.portfolios.find("one") is None

    asyncio.run(scenario())


def test_picker_renames_but_not_default(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new one SBER", pause=0.3)
            await enter(pilot, app, "/portfolios", pause=0.2)
            await pilot.press("r")
            await pilot.pause(0.1)
            app.screen.query_one("#portfolio-name-input", Input).value = "renamed"
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.portfolios.find("renamed") is not None
            assert app.portfolios.find("one") is None

            await enter(pilot, app, "/portfolio use default", pause=0.3)
            await enter(pilot, app, "/portfolios", pause=0.2)
            await pilot.press("r")
            await pilot.pause(0.1)
            assert "защищён" in str(app.screen.query_one("#portfolios-hint").content)
            await pilot.press("escape")

    asyncio.run(scenario())


def test_command_rename_and_edit_of_default_are_refused(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio rename other", pause=0.2)
            assert "защищён" in feed_text(app)
            assert app.portfolios.find("default") is not None
            await enter(pilot, app, "/portfolio edit", pause=0.2)
            assert "защищён" in feed_text(app)
            await enter(pilot, app, "/portfolio add SBER", pause=0.2)
            assert "защищён" in feed_text(app)
            await enter(pilot, app, "/portfolio remove SBER", pause=0.2)
            assert "защищён" in feed_text(app)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# add / remove


def test_add_remove_and_the_empty_guard(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/portfolio add LKOH", pause=0.2)
            assert app.portfolios.find("my").tickers == ("SBER", "GAZP", "LKOH")
            await enter(pilot, app, "/portfolio remove gazp", pause=0.2)
            assert app.portfolios.find("my").tickers == ("SBER", "LKOH")
            await enter(pilot, app, "/portfolio remove SBER LKOH", pause=0.2)
            assert "Портфель не может быть пустым" in feed_text(app)
            assert app.portfolios.find("my").tickers == ("SBER", "LKOH")

    asyncio.run(scenario())


def test_edit_updates_name_and_composition_in_one_write(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER", pause=0.3)
            await enter(pilot, app, "/portfolio edit", pause=0.3)
            assert isinstance(app.screen, PortfolioFormScreen)
            form = app.screen
            form.query_one("#pf-name", Input).value = "renamed"
            form.query_one("#pf-tickers", TextArea).text = "GAZP LKOH"
            await pilot.click("#pf-save")
            await pilot.pause(0.4)
            portfolio = app.portfolios.find("renamed")
            assert portfolio is not None
            assert portfolio.tickers == ("GAZP", "LKOH")
            assert app.chats.current.portfolio_id == portfolio.id

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# persistence and clone


def test_portfolio_choice_is_persisted_per_chat(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            chat_id = app.chats.current.id

        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            assert app.chats.current.id == chat_id
            assert app.chats.current.portfolio_id == portfolio_id(app, "my")

    asyncio.run(scenario())


def test_deleted_portfolio_falls_back_to_default(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER", pause=0.3)
            gone = app.chats.current.portfolio_id
            assert gone is not None
            app.portfolio_store.delete(gone)

        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            assert app.chats.current.portfolio_id == DEFAULT_PORTFOLIO_ID
            assert "портфель: default" in app.query_one("#status", StatusLine).content

    asyncio.run(scenario())


def test_clone_takes_the_portfolio_snapshot(tmp_path) -> None:
    sink: dict = {}

    async def scenario() -> None:
        app = build_app(tmp_path, runner_into(sink))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/demo")
            card = await wait_run(pilot, app)
            run_id = card.run.id
            await enter(pilot, app, "/portfolio use default", pause=0.3)

            await enter(pilot, app, f"/clone {run_id[:8]}", pause=0.3)
            assert app.chats.current.portfolio_id == portfolio_id(app, "my")
            # The snapshot stays in the run, not in the chat context.
            assert "portfolio" not in app.chats.current.sample

    asyncio.run(scenario())


def test_clone_of_a_deleted_portfolio_warns_and_uses_default(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/demo")
            card = await wait_run(pilot, app)
            run_id = card.run.id
            gone = app.chats.current.portfolio_id
            assert gone is not None
            app.portfolio_store.delete(gone)

            await enter(pilot, app, f"/clone {run_id[:8]}", pause=0.3)
            assert app.chats.current.portfolio_id == DEFAULT_PORTFOLIO_ID
            assert "не найден" in feed_text(app)

    asyncio.run(scenario())


# ----------------------------------------------------------------------
# surfaces: params, status, run card, log


def test_params_and_status_show_the_active_portfolio(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/params show", pause=0.2)
            rows = last_table(app)["rows"]
            assert rows[0] == ["portfolio", "my (2 тикеров)"]
            assert "max_names" not in [row[0] for row in rows]

            await enter(pilot, app, "/status", pause=0.2)
            status_rows = dict(last_table(app)["rows"])
            assert status_rows["портфель"] == "my (2 тикеров)"
            assert status_rows["портфелей"] == "2"

            await enter(pilot, app, "/doctor", pause=0.2)
            doctor_rows = dict(last_table(app)["rows"])
            assert doctor_rows["портфель default"].startswith("на месте")

    asyncio.run(scenario())


def test_run_card_shows_the_portfolio_and_the_warning(tmp_path) -> None:
    sink: dict = {}

    async def scenario() -> None:
        app = build_app(
            tmp_path,
            runner_into(sink, message="Эксперимент рассчитан на большее число имён: результаты могут быть менее надёжными."),
        )
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/run")
            await wait_run(pilot, app)
            card = app.transcript.cards()[-1]
            from io import StringIO

            from rich.console import Console

            output = StringIO()
            Console(file=output, width=110, force_terminal=False, color_system=None).print(
                card._build(100)
            )
            rendered = output.getvalue()
            assert "Портфель: my" in rendered
            assert "менее надёжными" in rendered

    asyncio.run(scenario())


def test_log_lines_carry_their_level(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            app.write_log("просто строка")
            app.write_log("предупреждение", level=logging.WARNING)
            app.write_log("ошибка", level=logging.ERROR)
            levels = [line.level for line in app._log_lines]
            assert levels[-3:] == [logging.INFO, logging.WARNING, logging.ERROR]

            warning = render_line(app._log_lines[-2])
            assert isinstance(warning, Text)
            assert warning.style == "yellow"
            assert "предупреждение" in warning.plain
            error = render_line(app._log_lines[-1])
            assert isinstance(error, Text) and error.style == "red"
            info = render_line(app._log_lines[-3])
            assert isinstance(info, str)

    asyncio.run(scenario())


def test_log_screen_accepts_plain_and_levelled_lines(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            app.write_log("предупреждение", level=logging.WARNING)
            await pilot.press("ctrl+o")
            await pilot.pause(0.3)
            assert type(app.screen).__name__ == "LogScreen"
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ != "LogScreen"

    asyncio.run(scenario())


def test_line_style_levels() -> None:
    assert line_style(logging.DEBUG) == ""
    assert line_style(logging.INFO) == ""
    assert line_style(logging.WARNING) == "yellow"
    assert line_style(logging.ERROR) == "red"
    assert line_style(logging.CRITICAL) == "red"
    plain = LogLine(level=logging.INFO, text="x")
    assert render_line(plain) == "x"


def test_log_handler_forwards_the_level_into_the_buffer(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path, runner_into({}))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.15)
            logging.getLogger("tinvest.analytics.reliability").warning("мало имён")
            await pilot.pause(0.2)
            assert [line.level for line in app._log_lines][-1] == logging.WARNING
            assert "мало имён" in app._log_lines[-1].text
            # The modal renders it yellow without raising.
            await pilot.press("ctrl+o")
            await pilot.pause(0.2)
            assert type(app.screen).__name__ == "LogScreen"
            await pilot.press("escape")

    asyncio.run(scenario())


def test_renaming_a_portfolio_does_not_rewrite_history(tmp_path) -> None:
    sink: dict = {}

    async def scenario() -> None:
        app = build_app(tmp_path, runner_into(sink))
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause(0.15)
            await enter(pilot, app, "/portfolio new my SBER GAZP", pause=0.3)
            await enter(pilot, app, "/demo")
            card = await wait_run(pilot, app)
            snapshot = dict(card.run.sample["portfolio"])
            await enter(pilot, app, "/portfolio rename переименован", pause=0.3)
            assert app.portfolios.find("переименован") is not None
            # The saved run keeps the snapshot it was started with.
            assert card.run.sample["portfolio"] == snapshot
            assert snapshot["name"] == "my"

    asyncio.run(scenario())
