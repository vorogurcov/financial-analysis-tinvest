"""Headless Textual tests for the workbench shell."""

from __future__ import annotations

import asyncio

from textual.widgets import Checkbox, DataTable, Input, OptionList

from tinvest.runs.metadata import GitInfo
from tinvest.runs.service import RunService
from tinvest.runs.store import FileRunStore
from tinvest.tui.app import TinvestTui
from tinvest.tui.widgets.form import ParameterForm, parse_field


def fake_runner(**kwargs):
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
        "sample_meta": {"fingerprint": "sha256:test"},
    }


def build_app(tmp_path):
    service = RunService(
        FileRunStore(tmp_path),
        fake_runner,
        root=tmp_path,
        git_reader=lambda root: GitInfo("main", "abc", False),
    )
    return TinvestTui(service=service, token="token", demo=False)


def test_parse_field_bounds_and_types() -> None:
    integer = {"name": "window", "label": "Окно", "type": "integer", "min": 2, "max": 500, "default": 63}
    assert parse_field(integer, "126") == (126, None)
    assert parse_field(integer, "1")[1] is not None
    assert parse_field(integer, "501")[1] is not None
    assert parse_field(integer, "abc")[1] is not None
    assert parse_field(integer, "") == (63, None)

    number = {"name": "alpha", "label": "Alpha", "type": "number", "min": 0.0, "max": 1.0}
    assert parse_field(number, "0,05") == (0.05, None)
    assert parse_field(number, "2")[1] is not None


def test_app_mounts_and_runs_experiment(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            assert app.query_one("#experiments", OptionList).option_count == 5
            assert app.query_one("#tabs").active == "params"

            await pilot.press("r")
            for _ in range(30):
                await pilot.pause(0.1)
                if app.current_run is not None and not app._busy:
                    break

            assert app.current_run is not None
            assert app.current_run.status == "done"
            assert app.current_run.summary == {"n_tickers": 3, "mean_pair_corr": 0.4}
            assert app.query_one("#tabs").active == "summary"
            assert app.query_one("#history-table", DataTable).row_count == 1

    asyncio.run(scenario())


def test_correlation_form_requires_compare_ticker(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            options = app.query_one("#experiments", OptionList)
            options.highlighted = 2  # correlation
            options.action_select()
            await pilot.pause(0.1)

            assert app.current_experiment["id"] == "correlation"
            form = app.query_one(ParameterForm)
            form.query_one("#param-compare", Checkbox).value = True
            form.query_one("#param-ticker", Input).value = ""
            _sample, _params, errors = form.values()
            assert any("тикер" in error.lower() for error in errors)

            form.query_one("#param-ticker", Input).value = "sber"
            _sample, params, errors = form.values()
            assert errors == []
            assert params["compare"] is True
            assert params["ticker"] == "SBER"

    asyncio.run(scenario())


def test_history_opens_saved_run(tmp_path) -> None:
    async def scenario() -> None:
        app = build_app(tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.1)
            await pilot.press("r")
            for _ in range(30):
                await pilot.pause(0.1)
                if app.current_run is not None and not app._busy:
                    break
            run_id = app.current_run.id

            await pilot.press("h")
            await pilot.pause(0.1)
            assert app.query_one("#tabs").active == "history"
            table = app.query_one("#history-table", DataTable)
            assert table.row_count == 1
            table.move_cursor(row=0)
            await pilot.press("enter")
            await pilot.pause(0.2)

            assert app.current_run is not None
            assert app.current_run.id == run_id
            assert app.query_one("#tabs").active == "summary"

    asyncio.run(scenario())
