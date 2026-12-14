"""Unit tests for the command registry, completion, parameters and chat state."""

from __future__ import annotations

from datetime import timedelta
import json

import pytest

from tinvest.catalog import EXPERIMENTS, get_experiment
from tinvest.runs.models import Run, utc_now
from tinvest.tui.controllers.runs import resolve_short_id
from tinvest.tui.chats import Chat, ChatController, ChatEntry, ChatStore
from tinvest.tui.commands.completion import (
    apply_completion,
    complete_line,
    experiment_suggestions,
)
from tinvest.tui.commands.registry import (
    CommandSyntaxError,
    find_command,
    parse_command,
    suggest_command,
)
from tinvest.tui.params import params_table_rows, parse_field, split_key
from tinvest.tui.settings import SettingsStore, TuiSettings
from tinvest.tui.theme import display_theme, normalize_theme, resolve_theme


def test_parse_command_args_flags_and_quotes() -> None:
    parsed = parse_command('/history --experiment volume --status=done')
    assert parsed.name == "history"
    assert parsed.args == []
    assert parsed.flags == {"experiment": "volume", "status": "done"}

    quoted = parse_command('/new "my research"')
    assert quoted.name == "new"
    assert quoted.args == ["my research"]
    assert quoted.command is not None


def test_parse_command_aliases_and_suggestions() -> None:
    assert find_command("/q") is not None
    assert find_command("/cancel").name == "stop"  # type: ignore[union-attr]
    assert find_command("/nope") is None
    assert suggest_command("/ran") == "/run"
    assert suggest_command("/zzz") is None


def test_parse_command_unbalanced_quote_raises() -> None:
    with pytest.raises(CommandSyntaxError):
        parse_command('/new "unterminated')


def test_complete_commands_and_arguments() -> None:
    experiments = [
        {"id": "volume", "title": "Объём", "description": "Влияние объёма"},
        {"id": "correlation", "title": "Корреляции", "description": "Пары"},
    ]
    commands = complete_line("/ru", experiments=experiments)
    assert commands is not None
    assert commands.items[0].value == "/run"

    args = complete_line("/run ", experiments=experiments)
    assert args is not None
    assert {item.value for item in args.items} == {"volume", "correlation"}
    assert args.items[0].description

    keys = complete_line("/params set ", experiments=experiments, experiment_id="volume")
    assert keys is not None
    assert any(item.value == "volume.horizon" for item in keys.items)
    assert any(item.value == "sample.min_bars" for item in keys.items)

    statuses = complete_line("/history --status ", experiments=experiments)
    assert statuses is not None
    assert {item.value for item in statuses.items} >= {"done", "canceled"}

    modes = complete_line("/history --mode ", experiments=experiments)
    assert modes is not None
    assert {item.value for item in modes.items} == {"live", "demo"}

    modes = complete_line("/settings output ", experiments=experiments)
    assert modes is not None
    assert [item.value for item in modes.items] == ["data", "charts", "save"]

    assert complete_line("not a command", experiments=experiments) is None


def test_apply_completion_replaces_only_current_token() -> None:
    result = complete_line("/run vo", experiments=[{"id": "volume", "description": ""}])
    assert result is not None
    suggestion = result.items[0]
    assert apply_completion("/run vo", suggestion, result.start) == "/run volume"


def test_experiment_suggestions_keep_description() -> None:
    items = experiment_suggestions(
        [{"id": "volume", "title": "Объём", "description": "Аномальный оборот"}]
    )
    assert items[0].value == "volume"
    assert items[0].description == "Аномальный оборот"


def test_catalog_has_output_modes_and_correlation_fields() -> None:
    for experiment in EXPERIMENTS:
        assert experiment["output_modes"] == ("data", "charts", "save")
    correlation = get_experiment("correlation")
    assert correlation is not None
    fields = {field["name"]: field for field in correlation["fields"]}
    assert fields["compare"]["type"] == "boolean"
    assert fields["ticker"]["visible_if"] == {"compare": True}
    assert fields["ticker"]["uppercase"] is True


def test_parse_field_step_bounds_and_options() -> None:
    alpha = {
        "name": "alpha",
        "label": "Alpha",
        "type": "number",
        "min": 0.001,
        "max": 0.2,
        "step": 0.001,
        "default": 0.05,
    }
    assert parse_field(alpha, "0,05") == (0.05, None)
    assert parse_field(alpha, "0.0505")[1] is not None
    assert parse_field(alpha, "0.5")[1] is not None

    ticker = {
        "name": "ticker",
        "label": "Тикер",
        "type": "string",
        "default": "",
        "required": False,
        "uppercase": True,
    }
    assert parse_field(ticker, "sber") == ("SBER", None)
    assert parse_field(ticker, "") == ("", None)

    limited = {"name": "mode", "type": "string", "options": ("a", "b")}
    assert parse_field(limited, "a") == ("a", None)
    assert parse_field(limited, "c")[1] is not None


def test_split_key_forms() -> None:
    assert split_key("window", "correlation") == ("param", "window")
    assert split_key("correlation.window", "correlation") == ("param", "window")
    assert split_key("sample.min_bars", "correlation") == ("sample", "min_bars")
    assert split_key("volume.horizon", "correlation") is None
    assert split_key("nope", "correlation") is None


def test_settings_roundtrip_and_invalid_output_mode(tmp_path) -> None:
    store = SettingsStore(tmp_path)
    assert store.load() == TuiSettings()
    store.save(TuiSettings(theme="light", output_mode="charts", last_chat_id="abc"))
    loaded = store.load()
    assert loaded == TuiSettings(theme="light", output_mode="charts", last_chat_id="abc")

    (tmp_path / "tui.json").write_text(
        json.dumps({"theme": "ansi-dark", "output_mode": "bogus"}),
        encoding="utf-8",
    )
    assert store.load().output_mode == "data"

    # Legacy files with the old independent save flag fold into one mode.
    (tmp_path / "tui.json").write_text(
        json.dumps({"theme": "dark", "output_mode": "data", "save_real_charts": True}),
        encoding="utf-8",
    )
    assert store.load().output_mode == "save"
    (tmp_path / "tui.json").write_text(
        json.dumps({"theme": "dark", "output_mode": "data", "save_real_charts": False}),
        encoding="utf-8",
    )
    assert store.load().output_mode == "data"
    (tmp_path / "tui.json").write_text(
        json.dumps({"theme": "dark", "output_mode": "charts", "save_real_charts": True}),
        encoding="utf-8",
    )
    assert store.load().output_mode == "charts"


def _chat(chat_id: str, name: str, *, minutes: int = 0) -> Chat:
    moment = utc_now() + timedelta(minutes=minutes)
    return Chat(id=chat_id, name=name, created_at=moment, updated_at=moment)


def test_chat_store_crud_and_last(tmp_path) -> None:
    store = ChatStore(tmp_path / "chats")
    first = _chat("one", "main", minutes=0)
    second = _chat("two", "research", minutes=1)
    store.save(first)
    store.save(second)

    assert [chat.id for chat in store.list()] == ["two", "one"]
    assert store.last() is not None and store.last().id == "two"
    assert store.load("one") is not None

    controller = ChatController(store)
    controller.open_last()
    assert controller.current is not None and controller.current.id == "two"
    assert controller.rename("renamed") is True
    assert store.load("two").name == "renamed"  # type: ignore[union-attr]
    assert controller.delete("one") is True
    assert store.load("one") is None
    assert controller.delete("two") is False  # current chat is protected


def test_chat_entries_roundtrip_and_unknown_kind(tmp_path) -> None:
    store = ChatStore(tmp_path / "chats")
    chat = _chat("c", "main")
    chat.entries.append(ChatEntry(kind="run", ts="2026-01-01T00:00:00+00:00", run_id="abc"))
    chat.entries.append(ChatEntry.from_dict({"kind": "broken", "ts": "x", "text": "?"}))
    store.save(chat)
    loaded = store.load("c")
    assert loaded is not None
    assert loaded.entries[0].run_id == "abc"
    assert loaded.entries[1].kind == "info"

    (tmp_path / "chats" / "bad.json").write_text("{not json", encoding="utf-8")
    assert [item.id for item in store.list()] == ["c"]


def test_legacy_switch_notice_is_dropped_on_load(tmp_path) -> None:
    store = ChatStore(tmp_path / "chats")
    chat = _chat("c", "main")
    chat.entries.append(
        ChatEntry(kind="info", ts="2026-01-01T00:00:00+00:00", text="Открыт чат «main».")
    )
    chat.entries.append(
        ChatEntry(kind="info", ts="2026-01-01T00:00:01+00:00", text="Полезное сообщение")
    )
    # A note that merely mentions the phrase is user content and must survive.
    chat.entries.append(
        ChatEntry(kind="note", ts="2026-01-01T00:00:02+00:00", text="Открыт чат в заметке")
    )
    store.save(chat)
    loaded = store.load("c")
    assert loaded is not None
    assert [entry.text for entry in loaded.entries] == [
        "Полезное сообщение",
        "Открыт чат в заметке",
    ]


def test_chat_name_generation_avoids_duplicates(tmp_path) -> None:
    store = ChatStore(tmp_path / "chats")
    controller = ChatController(store)
    first = controller.create("chat-1")
    second = controller.create()
    assert first.name == "chat-1"
    assert second.name == "chat-2"


def test_theme_resolution_priority_and_aliases() -> None:
    assert normalize_theme("dark") == "textual-dark"
    assert normalize_theme("ansi-light") == "ansi-light"
    assert normalize_theme("no-such-theme") == "textual-dark"
    assert display_theme("textual-dark") == "dark"
    assert display_theme("textual-light") == "light"
    assert display_theme("nord") == "nord"
    assert resolve_theme(None, {}) == "textual-dark"
    assert resolve_theme("light", {}) == "textual-light"
    assert resolve_theme("light", {"TINVEST_TUI_THEME": "ansi-dark"}) == "ansi-dark"
    assert resolve_theme("light", {"TINVEST_TUI_THEME": "bogus"}) == "textual-dark"


def test_resolve_short_id_full_prefix_and_ambiguity() -> None:
    now = utc_now()

    def make(run_id: str) -> Run:
        return Run(
            id=run_id,
            experiment="volume",
            status="done",
            created_at=now,
            updated_at=now,
        )

    runs = [make("abcdef12-0000"), make("abcdef34-0000"), make("12345678-0000")]
    exact, error = resolve_short_id(runs, "abcdef12-0000")
    assert exact is not None and exact.id == "abcdef12-0000" and error is None

    unique, error = resolve_short_id(runs, "1234")
    assert unique is not None and unique.id == "12345678-0000" and error is None

    ambiguous, error = resolve_short_id(runs, "abcdef")
    assert ambiguous is None and error is not None and "Неоднозначный" in error

    missing, error = resolve_short_id(runs, "ffff")
    assert missing is None and error is not None and "не найден" in error

    empty, error = resolve_short_id(runs, "  ")
    assert empty is None and error is not None


def test_run_model_mode_defaults_for_old_json() -> None:
    payload = Run(
        id="r",
        experiment="volume",
        status="done",
        created_at=utc_now(),
        updated_at=utc_now(),
    ).to_dict()
    payload.pop("mode")
    loaded = Run.from_dict(payload)
    assert loaded.mode == "live"


def test_complete_portfolio_commands() -> None:
    from types import SimpleNamespace

    portfolios = [
        SimpleNamespace(id="default", name="default", tickers=("SBER", "GAZP"), is_default=True),
        SimpleNamespace(id="x", name="мой", tickers=("LKOH",), is_default=False),
    ]
    tickers = ["SBER", "GAZP", "LKOH"]
    experiments = [{"id": "volume", "title": "Объём", "description": ""}]

    subcommands = complete_line(
        "/portfolio ", experiments=experiments, portfolios=portfolios, portfolio_tickers=tickers
    )
    assert subcommands is not None
    assert {item.value for item in subcommands.items} == {
        "show",
        "use",
        "new",
        "edit",
        "rename",
        "add",
        "remove",
    }

    names = complete_line(
        "/portfolio use ", experiments=experiments, portfolios=portfolios, portfolio_tickers=tickers
    )
    assert names is not None
    assert {item.value for item in names.items} == {"default", "мой"}
    assert any(item.description == "2 тикеров · защищён" for item in names.items)

    edit_names = complete_line(
        "/portfolio edit d", experiments=experiments, portfolios=portfolios, portfolio_tickers=tickers
    )
    assert edit_names is not None
    assert [item.value for item in edit_names.items] == ["default"]

    for line in ("/portfolio add ", "/portfolio remove ", "/portfolio new мой "):
        result = complete_line(
            line, experiments=experiments, portfolios=portfolios, portfolio_tickers=tickers
        )
        assert result is not None
        assert {item.value for item in result.items} == set(tickers)

    # A new portfolio's name is free text, so the first argument is not completed.
    new_name = complete_line(
        "/portfolio new ", experiments=experiments, portfolios=portfolios, portfolio_tickers=tickers
    )
    assert new_name is not None and new_name.items == []

    empty = complete_line("/portfolios ", experiments=experiments)
    assert empty is not None and empty.items == []


def test_params_table_puts_the_portfolio_first() -> None:
    rows = params_table_rows(
        "volume",
        {"min_bars": 252, "return_jump": 0.5, "refresh": False},
        {},
        portfolio="мой (2 тикеров)",
    )
    assert rows[0] == ["portfolio", "мой (2 тикеров)"]
    keys = [row[0] for row in rows]
    assert "max_names" not in keys
    assert "sample.min_bars" in keys
