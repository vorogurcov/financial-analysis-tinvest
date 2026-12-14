"""Tinvest TUI: a terminal research chat.

One scrolling transcript, one composer, slash commands. Experiment results are
inline run cards; chats are named sessions with their own feed and context.
There is no Workbench, tab bar or separate run viewer.
"""

from __future__ import annotations

from functools import partial
import importlib.metadata
import logging
import os
from pathlib import Path
import threading
import time
from collections import deque
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import Header, Static

from tinvest.catalog import list_experiments
from tinvest.common.paths import project_root
from tinvest.execution.period import resolve_period
from tinvest.portfolios.controller import PortfolioController
from tinvest.portfolios.models import DEFAULT_PORTFOLIO_ID, Portfolio
from tinvest.portfolios.store import PortfolioStore
from tinvest.runs.models import ERROR, QUEUED, Run
from tinvest.runs.service import RunService
from tinvest.tui.chats import Chat, ChatController, ChatEntry, ChatStore
from tinvest.tui.commands.completion import (
    CompletionResult,
    apply_completion,
    complete_line,
)
from tinvest.tui.commands.registry import (
    CommandSyntaxError,
    ParsedCommand,
    find_command,
    parse_command,
    suggest_command,
)
from tinvest.tui.controllers.runs import ChatRunState, RunController
from tinvest.tui.controllers.transcript import (
    SearchHit,
    command_entry,
    experiment_entry,
    message_entry,
    note_entry,
    run_entry,
    search_entries,
    table_entry,
)
from tinvest.tui.design.text import hint_line, mode_label, status_label
from tinvest.tui.params import (
    defaults,
    field_by_name,
    format_value,
    params_table_rows,
    parse_field,
    sample_field_by_name,
    split_key,
    suggest_key,
)
from tinvest.tui.render import summary_lines
from tinvest.tui.settings import OUTPUT_MODES, SettingsStore
from tinvest.tui.theme import (
    THEME_CHOICES,
    display_theme,
    is_ascii,
    normalize_theme,
    resolve_theme,
    theme_choices,
)
from tinvest.tui.widgets.chat_picker import ChatAction, ChatPicker
from tinvest.tui.widgets.composer import Composer
from tinvest.tui.widgets.confirm import ConfirmScreen
from tinvest.tui.widgets.experiment_picker import ExperimentPicker
from tinvest.tui.widgets.help_modal import HelpScreen
from tinvest.tui.widgets.history_modal import HistoryScreen
from tinvest.tui.widgets.log_modal import LogLine, LogScreen
from tinvest.tui.widgets.param_form import ParamFormScreen
from tinvest.tui.widgets.portfolio_form import PortfolioFormScreen
from tinvest.tui.widgets.portfolio_picker import PortfolioAction, PortfolioPicker
from tinvest.tui.widgets.run_card import EXPLICIT_CHART_HEIGHT, INLINE_CHART_HEIGHT, RunCard
from tinvest.tui.widgets.search_modal import SearchScreen
from tinvest.tui.widgets.settings_modal import SettingsScreen
from tinvest.tui.widgets.status_line import StatusLine
from tinvest.tui.widgets.suggestion_list import SuggestionList
from tinvest.tui.widgets.transcript import Transcript
from tinvest.tui.widgets.transcript_entry import (
    command_widget,
    experiment_widget,
    link_widget,
    message_widget,
    note_widget,
    run_placeholder_widget,
    table_widget,
)

logger = logging.getLogger(__name__)

DEFAULT_EXPERIMENT = "distribution"


def _load_ticker_options() -> list[dict[str, str]]:
    """Included tickers from ClickHouse, the only catalog source.

    Imported lazily so a demo TUI starts without the ClickHouse layer, and so a
    missing driver cannot break the app at import time.
    """
    from tinvest.clickhouse.catalog import included_tickers

    return included_tickers()


class _LogHandler(logging.Handler):
    """Mirror ``tinvest`` log records into the in-app log buffer."""

    def __init__(self, app: "TinvestTui") -> None:
        super().__init__()
        self.app = app

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            if threading.current_thread() is threading.main_thread():
                self.app.write_log(message, level=record.levelno)
            else:
                self.app.call_from_thread(self.app.write_log, message, level=record.levelno)
        except Exception:  # noqa: BLE001 — logging must never break the app
            pass


class TinvestTui(App[None]):
    """Terminal research chat with chats, commands, runs and cancellation."""

    TITLE = "TINVEST"
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    Screen {
        background: $background;
    }
    Header {
        background: $panel;
    }
    #transcript {
        height: 1fr;
    }
    #palette {
        margin: 0 1;
    }
    #composer {
        margin: 0 1;
    }
    #hint {
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    #status {
        background: $panel;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "search", "Поиск", show=False, priority=True),
        Binding("ctrl+c", "interrupt", "Отмена", show=False, priority=True),
        Binding("ctrl+q", "quit_app", "Выход", show=False, priority=True),
        Binding("ctrl+l", "redraw", "Перерисовать", show=False, priority=True),
        Binding("ctrl+o", "toggle_log", "Лог", show=False, priority=True),
        Binding("f1", "help", "Справка", show=False),
        Binding("up", "palette_up", "", show=False, priority=True),
        Binding("down", "palette_down", "", show=False, priority=True),
        Binding("left", "open_sessions", "", show=False, priority=True),
        Binding("tab", "complete", "", show=False, priority=True),
        Binding("escape", "escape", "", show=False, priority=True),
        Binding("question_mark", "question_help", "", show=False, priority=True),
        Binding("pageup", "page_up", "", show=False, priority=True),
        Binding("pagedown", "page_down", "", show=False, priority=True),
        Binding("n", "search_next", "", show=False, priority=True),
        Binding("N", "search_previous", "", show=False, priority=True),
        *[
            Binding(str(number), f"palette_pick({number - 1})", "", show=False, priority=True)
            for number in range(1, 10)
        ],
    ]

    def __init__(
        self,
        *,
        service: RunService,
        token: str | None = None,
        demo: bool = False,
        state_dir: Path | str | None = None,
        chat_id: str | None = None,
        experiments: list[dict[str, Any]] | None = None,
        ticker_options: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.token = token
        self.demo = demo
        self.default_mode = "demo" if demo else "live"
        self.experiments = experiments or list_experiments()
        self.state_dir = Path(state_dir) if state_dir is not None else project_root() / "data" / "state"
        self.settings_store = SettingsStore(self.state_dir)
        self.settings = self.settings_store.load()
        self.chat_store = ChatStore(self.state_dir / "chats")
        self.chats = ChatController(self.chat_store)
        self.portfolio_store = PortfolioStore(self.state_dir / "portfolios")
        self.portfolios = PortfolioController(self.portfolio_store)
        # Explicit, not in the controller constructor (P1-3): building the app
        # must not write to disk, but opening it must guarantee the default.
        try:
            self.portfolios.ensure_default()
        except OSError:
            logger.warning("Could not ensure the default portfolio", exc_info=True)
        self.initial_chat_id = chat_id
        self._ticker_options = ticker_options
        # Why the catalog could not be loaded, so ``/doctor`` can say
        # "недоступен" instead of pretending there are no instruments.
        self._ticker_catalog_error: str | None = None
        self.run_controller = RunController(
            service,
            on_update=self._on_run_update,
            on_finish=self._on_run_finish,
        )
        self._poll_timer = None
        self._log_handler: _LogHandler | None = None
        self._log_lines: deque[LogLine] = deque(maxlen=2000)
        self._completion: CompletionResult | None = None
        self._search_hits: list[SearchHit] = []
        self._forced_charts: set[str] = set()
        self._search_index = -1
        self._highlighted_entry: int | None = None
        self._quit_armed_at = 0.0
        self._recovered = 0
        self._poll_error_reported = False

    # ------------------------------------------------------------------
    # layout

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield Transcript(id="transcript")
        yield SuggestionList(id="palette")
        yield Composer(
            id="composer",
            placeholder="Введите / для команд; текст без / — заметка в журнал",
        )
        yield Static(hint_line(unicode=not is_ascii()), id="hint")
        yield StatusLine(id="status")

    async def on_mount(self) -> None:
        self.theme = resolve_theme(self.settings.theme)
        self._install_logging()
        try:
            self._recovered = self.service.recover()
        except Exception as exc:  # noqa: BLE001 — a DB outage must not crash the UI
            self.write_log(f"Не удалось восстановить историю: {exc}")
        try:
            # Queued runs survived the restart; resume them in FIFO order.
            self.service.advance()
        except Exception as exc:  # noqa: BLE001 — a read error must not block the UI
            self.write_log(f"Не удалось продолжить очередь: {exc}")
        chat = self.chats.open_last(chat_id=self.initial_chat_id or self.settings.last_chat_id)
        self._remember_chat(chat)
        await self._after_chat_open(chat, initial=True)
        self.query_one(Composer).focus()
        self._start_polling()
        self._update_status()

    def on_unmount(self) -> None:
        self._stop_polling()
        try:
            self.chats.flush()
        except OSError:
            pass
        if self._log_handler is not None:
            logging.getLogger("tinvest").removeHandler(self._log_handler)

    # ------------------------------------------------------------------
    # startup / chat lifecycle

    def _install_logging(self) -> None:
        self._log_handler = _LogHandler(self)
        self._log_handler.setFormatter(logging.Formatter("%(message)s"))
        root = logging.getLogger("tinvest")
        root.addHandler(self._log_handler)
        root.setLevel(logging.INFO)

    def _remember_chat(self, chat: Chat) -> None:
        self.settings.last_chat_id = chat.id
        try:
            self.settings_store.save(self.settings)
        except OSError:
            pass
        composer = self.query_one(Composer)
        composer.set_history(chat.command_history)
        composer.value = ""

    def _bootstrap_chat(self, chat: Chat) -> None:
        known = {str(experiment["id"]) for experiment in self.experiments}
        if chat.experiment_id not in known:
            chat.experiment_id = DEFAULT_EXPERIMENT if DEFAULT_EXPERIMENT in known else next(iter(known), DEFAULT_EXPERIMENT)
        sample_defaults, param_defaults = defaults(chat.experiment_id)
        chat.sample = {**sample_defaults, **{key: value for key, value in chat.sample.items() if key in sample_defaults}}
        chat.params = {**param_defaults, **{key: value for key, value in chat.params.items() if key in param_defaults}}
        # A deleted portfolio (or a chat from before portfolios existed) falls
        # back to default, and the self-healed id is persisted.
        chat.portfolio_id = self._active_portfolio().id
        self.chats.touch()

    async def _after_chat_open(self, chat: Chat, *, initial: bool = False) -> None:
        self._bootstrap_chat(chat)
        self._remember_chat(chat)
        await self._rebuild_transcript()
        if not chat.entries:
            await self._welcome(chat)
        if initial and self._recovered:
            await self._message("info", f"Закрыто прерванных прогонов: {self._recovered}.")
        self._update_status()

    async def _welcome(self, chat: Chat) -> None:
        await self._message("info", f"Tinvest TUI · чат «{chat.name}»")
        await self._message(
            "info",
            "Строка без «/» — заметка в журнал. /help — команды. "
            "/experiment — выбрать эксперимент. /run — запустить. /demo — синтетика.",
        )

    # ------------------------------------------------------------------
    # transcript rendering

    @property
    def transcript(self) -> Transcript:
        return self.query_one(Transcript)

    def _widget_for(self, entry: ChatEntry, index: int) -> Any:
        if entry.kind == "command":
            return command_widget(entry, index)
        if entry.kind == "note":
            return note_widget(entry, index)
        if entry.kind in {"info", "warn", "error"}:
            return message_widget(entry, index)
        if entry.kind == "link":
            return link_widget(entry, index)
        if entry.kind == "table":
            return table_widget(entry, index)
        if entry.kind == "experiment":
            return experiment_widget(entry, index)
        if entry.kind == "run":
            run = self.service.get(entry.run_id) if entry.run_id else None
            if run is None:
                return run_placeholder_widget(entry, index)
            # `/charts` is a session-level "show this run expanded" action, not
            # a persisted preference: choosing data in /settings hides charts
            # even if they were opened explicitly earlier.
            explicit = run.id in self._forced_charts
            return RunCard(
                run,
                output_mode=self.settings.output_mode,
                force_charts=explicit,
                chart_height=EXPLICIT_CHART_HEIGHT if explicit else INLINE_CHART_HEIGHT,
                entry_index=index,
            )
        return message_widget(entry, index)

    def _backfill_run_links(self, chat: Chat) -> None:
        """Add missing results-folder links from persisted run artifacts."""
        for entry in list(chat.entries):
            if entry.kind != "run" or not entry.run_id:
                continue
            run = self.service.get(entry.run_id)
            if run is None or run.chat_id != chat.id:
                continue
            self.chats.ensure_link_entry(chat.id, run)

    async def _rebuild_transcript(self) -> None:
        chat = self.chats.current
        if chat is None:
            return
        self._backfill_run_links(chat)
        widgets = [self._widget_for(entry, index) for index, entry in enumerate(chat.entries)]
        await self.transcript.rebuild(widgets)
        self._highlighted_entry = None
        # Returning to a chat must resume progress for runs that stayed alive
        # while another chat was open.
        for entry in chat.entries:
            if entry.kind == "run" and entry.run_id:
                run = self.service.get(entry.run_id)
                if run is not None and not run.is_terminal:
                    self.run_controller.watch(run)

    async def _add_entry(self, entry: ChatEntry) -> int:
        chat = self.chats.current
        if chat is None:
            return -1
        index = len(chat.entries)
        self.chats.add(entry)
        widget = self._widget_for(entry, index)
        await self.transcript.append(widget)
        self._update_status()
        return index

    async def _message(self, kind: str, text: str) -> None:
        await self._add_entry(message_entry(kind, text))

    def queue_message(self, kind: str, text: str) -> None:
        """Add a message from a synchronous action handler."""
        self.run_worker(self._message(kind, text), group="ui", exclusive=False)

    # ------------------------------------------------------------------
    # input events

    def on_input_changed(self, event: Any) -> None:
        if getattr(event.input, "id", None) != "composer":
            return
        composer = self.query_one(Composer)
        if composer.consume_history_echo(event.value):
            self._hide_palette()
            return
        self._refresh_palette(event.value)
        composer.reset_history_cursor()

    async def on_input_submitted(self, event: Any) -> None:
        if getattr(event.input, "id", None) != "composer":
            return
        event.stop()
        raw = event.value.strip()
        event.input.value = ""
        if not raw:
            self._hide_palette()
            return
        line = self._submit_line(raw)
        self._hide_palette()
        if not line or line == "/":
            return
        await self._execute_line(line)

    def _submit_line(self, line: str) -> str:
        """Complete the highlighted palette row when the user presses Enter.

        A bare ``/`` or a trailing space is treated as "show me options", not as
        "run the first one"; otherwise Enter confirms what the palette shows.
        """
        if not self._palette_visible() or self._completion is None:
            return line
        palette = self.safe_query(SuggestionList)
        suggestion = palette.current() if palette is not None else None
        if suggestion is None:
            return line
        query = line[self._completion.start :].strip()
        if not query:
            return line
        if query == suggestion.value.strip():
            return line
        # A bare, exact command word is not a prefix to expand: Enter on
        # ``/portfolio`` must run ``/portfolio``, not jump to ``/portfolios``.
        if self._completion.start == 0 and find_command(line) is not None:
            return line
        # Only expand a genuine prefix. Free-form arguments (/set horizon 10)
        # must not be silently replaced by an unrelated completion row.
        if not suggestion.value.lower().startswith(query.lower()):
            return line
        return apply_completion(line, suggestion, self._completion.start).strip()

    async def _execute_line(self, line: str) -> None:
        if not line.startswith("/"):
            await self._add_entry(note_entry(line))
            return
        try:
            parsed = parse_command(line)
        except CommandSyntaxError as exc:
            await self._message("error", f"Синтаксис команды: {exc}")
            return
        await self._add_entry(command_entry(parsed.raw))
        chat = self.chats.current
        if chat is not None:
            self.chats.remember_command(parsed.raw)
            composer = self.query_one(Composer)
        composer.set_history(chat.command_history)
        composer.value = ""
        if parsed.command is None:
            message = f"Неизвестная команда: /{parsed.name}"
            suggestion = suggest_command(parsed.name)
            if suggestion:
                message += f"\nВозможно, вы имели в виду {suggestion}."
            message += "\nВведите /help."
            await self._message("error", message)
            return
        handler = getattr(self, parsed.command.handler or f"cmd_{parsed.command.name}", None)
        if handler is None:  # pragma: no cover - registry consistency guard
            await self._message("error", f"У команды /{parsed.command.name} нет обработчика.")
            return
        try:
            result = handler(parsed)
            if hasattr(result, "__await__"):
                await result
        except Exception as exc:  # noqa: BLE001 — a command must not kill the app
            logger.exception("Command /%s failed", parsed.command.name)
            await self._message("error", f"Команда /{parsed.command.name} не выполнена: {exc}")

    # ------------------------------------------------------------------
    # palette and completion

    def _refresh_palette(self, text: str) -> None:
        palette = self.safe_query(SuggestionList)
        if palette is None or not text.startswith("/"):
            self._hide_palette()
            return
        runs: list[Any] = []
        charts: list[dict[str, Any]] = []
        head = text.strip().split(" ", 1)[0].lstrip("/")
        if head in {"open", "clone", "summary", "charts", "history"}:
            try:
                runs = self.service.list(limit=50)
            except Exception:  # noqa: BLE001 — palette stays usable without a DB
                runs = []
            if head == "charts":
                last = self.run_controller.last()
                charts = last.charts if last is not None else []
        result = complete_line(
            text,
            experiments=self.experiments,
            experiment_id=(self.chats.current.experiment_id if self.chats.current else DEFAULT_EXPERIMENT),
            runs=runs,
            charts=charts,
            portfolios=self.portfolios.list(),
            portfolio_tickers=self._portfolio_ticker_suggestions(),
        )
        if result is None or not result.items:
            self._hide_palette()
            return
        self._completion = result
        palette.set_items(result.items)
        palette.display = True

    def _hide_palette(self) -> None:
        palette = self.safe_query(SuggestionList)
        if palette is not None:
            palette.clear()
        self._completion = None

    def _palette_visible(self) -> bool:
        palette = self.safe_query(SuggestionList)
        return bool(palette is not None and palette.visible)

    def _composer_focused(self) -> bool:
        composer = self.safe_query(Composer)
        return bool(composer is not None and composer.has_focus)

    def _modal_open(self) -> bool:
        try:
            return isinstance(self.screen, ModalScreen)
        except Exception:  # noqa: BLE001 — before the screen stack exists
            return False

    def check_action(self, action: str, parameters: Any) -> bool | None:
        # A modal owns its own keys: never let a composer binding steal Escape
        # or arrows from it.
        if self._modal_open() and action in {
            "palette_up",
            "palette_down",
            "complete",
            "escape",
            "question_help",
            "palette_pick",
            "search_next",
            "search_previous",
            "page_up",
            "page_down",
            "open_sessions",
        }:
            return False
        if action == "open_sessions":
            # ``←`` only navigates when there is nothing to edit. With text in
            # the composer the unhandled key falls through to Input, which
            # moves the caret as usual.
            composer = self.safe_query(Composer)
            return bool(
                composer is not None and composer.has_focus and not composer.value
            )
        if action in {"palette_up", "palette_down"}:
            return self._palette_visible() or self._composer_focused()
        if action == "complete":
            return self._composer_focused()
        if action == "escape":
            return self._palette_visible() or self._composer_focused()
        if action == "question_help":
            composer = self.safe_query(Composer)
            return bool(composer is not None and composer.has_focus and not composer.value)
        if action == "palette_pick":
            return self._palette_visible()
        if action in {"search_next", "search_previous"}:
            return bool(self._search_hits) and not self._composer_focused()
        if action in {"page_up", "page_down"}:
            return self._composer_focused()
        if action == "search":
            return not self._modal_open()
        if action == "interrupt":
            # In a modal with no run, Ctrl+C should reach the input (copy/close).
            return not (self._modal_open() and not self.run_controller.is_active)
        return True

    def action_palette_up(self) -> None:
        palette = self.safe_query(SuggestionList)
        if palette is not None and palette.visible:
            palette.move(-1)
            return
        composer = self.query_one(Composer)
        if composer.history_previous():
            self._hide_palette()

    def action_palette_down(self) -> None:
        palette = self.safe_query(SuggestionList)
        if palette is not None and palette.visible:
            palette.move(1)
            return
        composer = self.query_one(Composer)
        if composer.history_next():
            self._hide_palette()

    def action_complete(self) -> None:
        composer = self.query_one(Composer)
        palette = self.safe_query(SuggestionList)
        if self._completion is None or palette is None or not palette.visible:
            self._refresh_palette(composer.value)
            palette = self.safe_query(SuggestionList)
            if self._completion is None or palette is None or not palette.visible:
                return
        suggestion = palette.current()
        if suggestion is None or self._completion is None:
            return
        new_line = apply_completion(composer.value, suggestion, self._completion.start)
        composer.value = new_line
        composer.cursor_position = len(new_line)
        composer.reset_history_cursor()
        self._refresh_palette(new_line)

    def handle_composer_digit(self, character: str) -> bool:
        """Quick-select a palette row by digit; called from the composer."""
        if not character.isdigit() or character == "0" or not self._palette_visible():
            return False
        palette = self.safe_query(SuggestionList)
        index = int(character) - 1
        if palette is None or index >= len(palette.items):
            return False
        self.action_palette_pick(index)
        return True

    def action_palette_pick(self, index: int) -> None:
        palette = self.safe_query(SuggestionList)
        if palette is None or not palette.visible or index >= len(palette.items):
            return
        palette.index = index
        self.action_complete()

    def action_escape(self) -> None:
        if self._palette_visible():
            self._hide_palette()
            return
        composer = self.safe_query(Composer)
        if composer is not None and composer.value:
            composer.value = ""
            composer.reset_history_cursor()

    # ------------------------------------------------------------------
    # global keys

    def action_search(self) -> None:
        self.push_screen(SearchScreen(self._searcher), self._on_search_result)

    def _searcher(self, query: str) -> list[SearchHit]:
        chat = self.chats.current
        if chat is None:
            return []
        runs: dict[str, Run] = {}
        for entry in chat.entries:
            if entry.kind == "run" and entry.run_id and entry.run_id not in runs:
                run = self.service.get(entry.run_id)
                if run is not None:
                    runs[entry.run_id] = run
        hits = search_entries(chat, query, runs=runs)
        self._search_hits = hits
        return hits

    async def _on_search_result(self, hit: SearchHit | None) -> None:
        composer = self.query_one(Composer)
        if hit is None:
            composer.focus()
            return
        if hit.index < 0:
            command_index = -1 - hit.index
            chat = self.chats.current
            if chat is not None and 0 <= command_index < len(chat.command_history):
                composer.value = chat.command_history[command_index]
                composer.cursor_position = len(composer.value)
                composer.focus()
            return
        self._search_index = self._search_hits.index(hit) if hit in self._search_hits else -1
        self._jump_to_hit(hit)
        self.transcript.focus()

    def _jump_to_hit(self, hit: SearchHit) -> None:
        if hit.index < 0:
            return
        transcript = self.query_one(Transcript)
        if self._highlighted_entry is not None:
            for child in transcript.children:
                if getattr(child, "entry_index", None) == self._highlighted_entry:
                    child.remove_class("search-hit")
        widget = transcript.scroll_to_entry(hit.index)
        if widget is not None:
            widget.add_class("search-hit")
            self._highlighted_entry = hit.index

    def action_search_next(self) -> None:
        self._cycle_search(1)

    def action_search_previous(self) -> None:
        self._cycle_search(-1)

    def _cycle_search(self, delta: int) -> None:
        if not self._search_hits:
            return
        self._search_index = (self._search_index + delta) % len(self._search_hits)
        hit = self._search_hits[self._search_index]
        if hit.index < 0:
            chat = self.chats.current
            command_index = -1 - hit.index
            if chat is not None and 0 <= command_index < len(chat.command_history):
                self.queue_message("info", f"История команд: {chat.command_history[command_index]}")
            return
        self._jump_to_hit(hit)

    def action_toggle_log(self) -> None:
        if isinstance(self.screen, LogScreen):
            self.screen.dismiss(None)
            return
        self.push_screen(LogScreen(list(self._log_lines)), self._refocus)

    def action_redraw(self) -> None:
        self.refresh()

    def action_page_up(self) -> None:
        self.transcript.action_page_up()

    def action_page_down(self) -> None:
        self.transcript.action_page_down()

    def action_help(self) -> None:
        self.push_screen(HelpScreen(), self._refocus)

    def action_question_help(self) -> None:
        self.action_help()

    def action_open_sessions(self) -> None:
        """``←`` on an empty composer: the session screen is the analog of /bg."""
        self._open_chat_picker()

    def action_interrupt(self) -> None:
        # A mouse selection wins over every Ctrl+C role: copy, don't cancel or
        # clear. Terminal users expect Ctrl+C to mean "copy" while text is
        # highlighted. Textual exposes the selection through the active screen.
        selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.notify("Скопировано в буфер обмена", timeout=1.5)
            return
        chat = self.chats.current
        if chat is not None and self._cancel_runs_for_chat(chat.id, announce=True):
            return
        composer = self.safe_query(Composer)
        if composer is not None and composer.value:
            composer.value = ""
            composer.reset_history_cursor()
            self._hide_palette()
            return
        now = time.monotonic()
        if now - self._quit_armed_at <= 2.0:
            self.exit()
            return
        self._quit_armed_at = now
        # Transient toast: the first Ctrl+C must not write a warning into the
        # persisted transcript, and the hint has to vanish by itself when the
        # second press never comes.
        self.notify(
            "Нажмите Ctrl+C ещё раз в течение 2 секунд, чтобы выйти.",
            severity="warning",
            timeout=2,
        )

    def action_quit_app(self) -> None:
        self._confirm_exit()

    def _confirm_exit(self) -> None:
        run = self.run_controller.active()
        queued = len(self.run_controller.queued())
        if run is None and queued == 0:
            self.chats.flush()
            self.exit()
            return
        if run is not None:
            text = (
                f"Выйти? Активный прогон #{run.id[:8]} будет прерван, "
                "очередь сохранится до следующего запуска"
            )
            text += f" ({queued} в очереди)." if queued else "."
        else:
            text = (
                f"Выйти? В очереди {queued}; прогоны сохранятся до следующего запуска."
            )
        self.push_screen(
            ConfirmScreen(text, confirm_label="Выйти"),
            self._on_exit_confirmed,
        )

    def _on_exit_confirmed(self, confirmed: bool | None) -> None:
        if confirmed:
            self.chats.flush()
            self.exit()

    # ------------------------------------------------------------------
    # run lifecycle

    def _card_for(self, run_id: str) -> RunCard | None:
        for card in self.query_one(Transcript).cards():
            if card.run.id == run_id:
                return card
        return None

    def _on_run_update(self, run: Run) -> None:
        chat = self.chats.current
        if chat is not None and run.chat_id == chat.id:
            card = self._card_for(run.id)
            if card is not None:
                card.set_run(run)
                card.cancel_requested = run.id in self.run_controller.cancel_requested_ids
                card.refresh_render()
        self._update_status()

    def _sync_run_link(self, run: Run) -> None:
        """Persist the link into the owner chat and append its widget if open."""
        if not run.chat_id:
            return
        added = self.chats.ensure_link_entry(run.chat_id, run)
        if not added:
            return
        chat = self.chats.current
        if chat is None or chat.id != run.chat_id:
            return
        index = len(chat.entries) - 1
        entry = chat.entries[index]
        widget = self._widget_for(entry, index)
        self.run_worker(self._append_transcript_widget(widget), group="ui", exclusive=False)

    async def _append_transcript_widget(self, widget: Any) -> None:
        try:
            await self.transcript.append(widget)
        except Exception:  # noqa: BLE001 — a link widget must not break polling
            logger.exception("Could not append transcript widget")

    def _on_run_finish(self, run: Run) -> None:
        chat = self.chats.current
        if chat is not None and run.chat_id == chat.id:
            card = self._card_for(run.id)
            if card is not None:
                card.set_run(run)
                card.cancel_requested = False
                card.refresh_render()
            self.chats.touch()
        elif chat is not None and run.chat_id is not None:
            # A background run must report back to whatever chat is open now;
            # its own card is rebuilt with the final status when visited.
            name = self.chats.name_of(run.chat_id) or run.chat_id[:8]
            self.queue_message(
                "info",
                f"«{name}»: {run.experiment} — {status_label(run.status)}",
            )
        self._sync_run_link(run)
        self._update_status()
        if run.status == ERROR:
            first_line = (run.error or "").strip().splitlines()
            logger.info("Run %s failed: %s", run.id[:8], first_line[0] if first_line else "unknown")

    def _start_polling(self) -> None:
        # The timer lives for the whole app: a queued run must be picked up even
        # when the chat that started it is no longer open.
        if self._poll_timer is None:
            self._poll_timer = self.set_interval(0.3, self._poll_tick)

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None

    def _refresh_active_card(self) -> None:
        """Re-render the active run card so its elapsed timer ticks every poll.

        Run status/updated_at do not change while a long phase (sample assembly
        or analytics) is running, so the status-driven update alone would leave
        the card frozen at the elapsed value from the phase change.
        """
        chat = self.chats.current
        active = self.run_controller.active()
        if chat is None or active is None or active.is_terminal or active.chat_id != chat.id:
            return
        card = self._card_for(active.id)
        if card is None:
            return
        card.cancel_requested = active.id in self.run_controller.cancel_requested_ids
        card.set_run(active)

    def _poll_tick(self) -> None:
        try:
            self.run_controller.poll()
        except Exception as exc:  # noqa: BLE001 — a read error must not kill the UI
            logger.exception("Failed to poll runs")
            if not self._poll_error_reported:
                self._poll_error_reported = True
                self.queue_message("error", f"Не удалось прочитать статус прогона: {exc}")
            return
        self._poll_error_reported = False
        self._refresh_active_card()
        self._update_status()

    def on_transcript_scroll(self) -> None:
        self._update_status()

    def _mark_cancelling(self, run: Run) -> None:
        card = self._card_for(run.id)
        if card is not None:
            card.cancel_requested = True
            card.refresh_render()
        self._update_status()
        self.queue_message("info", "Останавливаю после текущего шага…")

    def _cancel_runs_for_chat(self, chat_id: str, *, announce: bool = True) -> bool:
        """Cancel the active or queued runs of one chat, never another chat's."""
        active = self.run_controller.active()
        if active is not None and active.chat_id == chat_id:
            if active.id in self.run_controller.cancel_requested_ids:
                if announce:
                    self.queue_message(
                        "warn",
                        "Отмена уже запрошена; прогон остановится после текущего шага.",
                    )
                return True
            if self.run_controller.cancel(active.id):
                self._mark_cancelling(active)
                return True
            return False
        queued = self.run_controller.queued_for(chat_id)
        if not queued:
            return False
        canceled = [run for run in queued if self.run_controller.cancel(run.id)]
        if announce:
            if canceled:
                self.queue_message("info", f"Отменено до запуска: {len(canceled)}.")
            else:
                self.queue_message("warn", "Не удалось отменить прогоны в очереди.")
        self._update_status()
        return bool(canceled)

    # ------------------------------------------------------------------
    # status

    def _run_states(self) -> dict[str, ChatRunState]:
        """Per-chat run summary for the sessions screen."""
        states: dict[str, ChatRunState] = {}
        active = self.run_controller.active()
        if active is not None and active.chat_id:
            states[active.chat_id] = ChatRunState(active=active)
        for run in self.run_controller.queued():
            if not run.chat_id:
                continue
            current = states.get(run.chat_id) or ChatRunState()
            states[run.chat_id] = ChatRunState(
                active=current.active, queued=current.queued + 1
            )
        return states

    def _update_status(self) -> None:
        status = self.safe_query(StatusLine)
        chat = self.chats.current
        if status is None or chat is None:
            return
        active = self.run_controller.active()
        current_active = active if active is not None and active.chat_id == chat.id else None
        background = None
        if active is not None and active.chat_id != chat.id:
            name = self.chats.name_of(active.chat_id) if active.chat_id else None
            background = f"фон: {name or '—'} {active.experiment}"
        queued = len(self.run_controller.queued_for(chat.id))
        cancelling = bool(
            current_active is not None
            and current_active.id in self.run_controller.cancel_requested_ids
        )
        transcript = self.safe_query(Transcript)
        status.set_state(
            chat=chat.name,
            experiment=chat.experiment_id,
            portfolio=f"портфель: {self._active_portfolio().name}",
            run=current_active,
            queued=queued,
            background=background,
            output_mode=self.settings.output_mode,
            theme=display_theme(self.theme),
            cancelling=cancelling,
            new_entries=bool(transcript is not None and not transcript.at_bottom),
        )
        mode_source = current_active.mode if current_active is not None else self.default_mode
        self.sub_title = f"{chat.name} · {mode_label(mode_source)} · {self.settings.output_mode}"

    def safe_query(self, selector: Any) -> Any:
        try:
            return self.query_one(selector)
        except Exception:  # noqa: BLE001 — called from early lifecycle hooks
            return None

    def write_log(self, message: str, *, level: int = logging.INFO) -> None:
        stamp = time.strftime("%H:%M:%S")
        self._log_lines.append(LogLine(level=level, text=f"{stamp}  {message}"))

    def _refocus(self, _result: Any = None) -> None:
        """Return focus to the composer after a modal closes."""
        composer = self.safe_query(Composer)
        if composer is not None:
            composer.focus()

    # ------------------------------------------------------------------
    # experiment context

    def _experiment_id(self, name: str) -> str | None:
        cleaned = name.strip().lower()
        for experiment in self.experiments:
            if str(experiment["id"]).lower() == cleaned:
                return str(experiment["id"])
        return None

    async def _select_experiment(self, experiment_id: str) -> bool:
        resolved = self._experiment_id(experiment_id)
        if resolved is None:
            await self._message("error", f"Неизвестный эксперимент: {experiment_id}. /experiment — список.")
            return False
        chat = self.chats.current
        if chat is None:
            return False
        chat.experiment_id = resolved
        _sample_defaults, param_defaults = defaults(resolved)
        chat.params = {**param_defaults, **{key: value for key, value in chat.params.items() if key in param_defaults}}
        self.chats.touch()
        await self._add_entry(experiment_entry(resolved, chat.params))
        self._update_status()
        return True

    async def _on_experiment_pick(self, experiment_id: str | None) -> None:
        if experiment_id:
            await self._select_experiment(experiment_id)
        self._refocus()

    # ------------------------------------------------------------------
    # run start

    async def _start_run(self, experiment_id: str, mode: str | None) -> None:
        effective = mode or self.default_mode
        if effective == "live" and not self.token:
            await self._message(
                "error",
                "TINVEST_TOKEN не задан. Добавьте его в src/backend/.env, "
                "запустите tinvest-tui --demo или используйте /demo.",
            )
            return
        chat = self.chats.current
        if chat is None:
            return
        params = dict(chat.params)
        if (
            experiment_id == "correlation"
            and params.get("compare")
            and not str(params.get("ticker") or "").strip()
        ):
            await self._message("warn", "Сравнение с рынком включено, но тикер не задан: /params.")
            return
        # The single place where the portfolio is folded into the sample: /run,
        # /demo and every future run path go through here, and the run stores
        # the snapshot so later edits never rewrite history.
        sample = {
            **chat.sample,
            "portfolio": self.portfolios.materialize(self._active_portfolio()),
        }
        try:
            run = self.run_controller.enqueue(
                experiment=experiment_id,
                token=self.token or "",
                params=params,
                sample=sample,
                mode=effective,
                chat_id=chat.id,
                save_charts=self.settings.output_mode == "save",
                session_name=chat.name,
            )
        except (RuntimeError, ValueError) as exc:
            await self._message("error", f"Не удалось запустить: {exc}")
            return
        await self._add_entry(run_entry(run.id, run.mode))
        card = self._card_for(run.id)
        if card is not None:
            card.set_run(run)
        # Starting an experiment is an explicit "show me this" action: follow
        # the new card even if the feed was scrolled up before.
        self.transcript.follow_bottom()
        self._update_status()

    # ------------------------------------------------------------------
    # chat actions

    def _on_chat_action(self, action: ChatAction | None) -> None:
        if action is None:
            self._refocus()
            return
        self.run_worker(self._apply_chat_action(action), group="chat", exclusive=False)

    async def _apply_chat_action(self, action: ChatAction) -> None:
        if action.kind == "switch" and action.chat_id:
            chat = self.chats.switch(action.chat_id)
            if chat is None:
                await self._message("error", "Чат не найден.")
                return
            await self._after_chat_open(chat)
        elif action.kind == "new":
            chat = self.chats.create(action.name)
            await self._after_chat_open(chat)
            await self._message("info", f"Создан чат «{chat.name}».")
        elif action.kind == "rename" and action.chat_id and action.name:
            if self.chats.rename_chat(action.chat_id, action.name):
                await self._message("info", f"Чат переименован в «{action.name.strip()}».")
                self._update_status()
            else:
                await self._message("error", "Не удалось переименовать чат.")
        elif action.kind == "delete" and action.chat_id:
            if action.chat_id == (self.chats.current.id if self.chats.current else None):
                await self._message("warn", "Нельзя удалить открытый чат.")
                return
            if self.chats.delete(action.chat_id):
                await self._message("info", "Чат удалён.")
            else:
                await self._message("error", "Не удалось удалить чат.")
        self._refocus()

    # ------------------------------------------------------------------
    # commands: chats

    async def cmd_new(self, parsed: ParsedCommand) -> None:
        name = " ".join(parsed.args).strip() or None
        chat = self.chats.create(name)
        await self._after_chat_open(chat)
        await self._message("info", f"Создан чат «{chat.name}».")

    async def cmd_chats(self, parsed: ParsedCommand) -> None:
        del parsed
        self._open_chat_picker()

    def _open_chat_picker(self) -> None:
        current = self.chats.current
        self.push_screen(
            ChatPicker(
                self.chat_store.list(),
                current_id=current.id if current else None,
                runs_by_chat=self._run_states(),
                state_provider=self._run_states,
            ),
            self._on_chat_action,
        )

    async def cmd_rename(self, parsed: ParsedCommand) -> None:
        name = " ".join(parsed.args).strip()
        if not name:
            await self._message("error", "Использование: /rename <name>")
            return
        if self.chats.rename(name):
            self._update_status()
            await self._message("info", f"Чат переименован в «{name}».")
        else:
            await self._message("error", "Не удалось переименовать чат.")

    # ------------------------------------------------------------------
    # portfolios

    def _active_portfolio(self) -> Portfolio:
        chat = self.chats.current
        return self.portfolios.active(chat.portfolio_id if chat is not None else None)

    def _portfolio_ticker_suggestions(self) -> list[str]:
        """Active tickers first, then whatever the last catalog knows about."""
        tickers: list[str] = []
        seen: set[str] = set()
        for ticker in self._active_portfolio().tickers:
            if ticker not in seen:
                seen.add(ticker)
                tickers.append(ticker)
        for ticker, _name in self._tickers():
            if ticker not in seen:
                seen.add(ticker)
                tickers.append(ticker)
        return tickers

    async def _switch_portfolio(self, portfolio: Portfolio, *, created: bool = False) -> None:
        chat = self.chats.current
        if chat is None:
            return
        chat.portfolio_id = portfolio.id
        self.chats.touch()
        self._update_status()
        prefix = "Создан портфель" if created else "Портфель переключён на"
        await self._message(
            "info",
            f"{prefix} «{portfolio.name}» ({len(portfolio.tickers)} тикеров). "
            "Следующие прогоны — по нему.",
        )

    def _open_portfolio_form(
        self,
        *,
        create: bool,
        name: str,
        tickers: tuple[str, ...],
        portfolio_id: str | None = None,
    ) -> None:
        title = "Новый портфель" if create else f"Портфель «{name}»"
        self.push_screen(
            PortfolioFormScreen(
                title=title,
                name=name,
                tickers=tickers,
                create=create,
            ),
            partial(
                self._on_portfolio_form_result,
                create=create,
                portfolio_id=portfolio_id,
            ),
        )

    async def _on_portfolio_form_result(
        self,
        result: tuple[str, tuple[str, ...]] | None,
        *,
        create: bool,
        portfolio_id: str | None,
    ) -> None:
        if result is None:
            self._refocus()
            return
        name, tickers = result
        try:
            if create:
                created = self.portfolios.create(name or None, tickers)
                await self._switch_portfolio(created, created=True)
            elif portfolio_id is None or not self.portfolios.update(
                portfolio_id, name=name, tickers=tickers
            ):
                await self._message("error", "Не удалось сохранить портфель.")
            else:
                updated = self.portfolios.get(portfolio_id)
                if updated is not None:
                    await self._message(
                        "info",
                        f"Портфель «{updated.name}» обновлён ({len(updated.tickers)} тикеров).",
                    )
                self._update_status()
        except ValueError as exc:
            await self._message("error", str(exc))
        except OSError as exc:
            await self._message("error", f"Не удалось сохранить портфель: {exc}")
        self._refocus()

    def _on_portfolio_action(self, action: PortfolioAction | None) -> None:
        if action is None:
            self._refocus()
            return
        self.run_worker(self._apply_portfolio_action(action), group="portfolio", exclusive=False)

    async def _apply_portfolio_action(self, action: PortfolioAction) -> None:
        if action.kind == "switch" and action.portfolio_id:
            portfolio = self.portfolios.get(action.portfolio_id)
            if portfolio is None:
                await self._message("error", "Портфель не найден.")
            else:
                await self._switch_portfolio(portfolio)
        elif action.kind == "new":
            self._open_portfolio_form(create=True, name=action.name or "", tickers=())
        elif action.kind == "rename" and action.portfolio_id and action.name:
            await self._rename_portfolio(action.portfolio_id, action.name)
        elif action.kind == "edit" and action.portfolio_id:
            portfolio = self.portfolios.get(action.portfolio_id)
            if portfolio is None:
                await self._message("error", "Портфель не найден.")
            else:
                self._open_portfolio_form(
                    create=False,
                    name=portfolio.name,
                    tickers=portfolio.tickers,
                    portfolio_id=portfolio.id,
                )
        elif action.kind == "delete" and action.portfolio_id:
            if self.portfolios.delete(action.portfolio_id, active_id=self._active_portfolio().id):
                await self._message("info", "Портфель удалён.")
                self._update_status()
            else:
                await self._message(
                    "warn", "Нельзя удалить портфель default или активный портфель."
                )
        if not self._modal_open():
            self._refocus()

    async def _rename_portfolio(self, portfolio_id: str, name: str) -> bool:
        try:
            renamed = self.portfolios.rename(portfolio_id, name)
        except ValueError as exc:
            await self._message("error", str(exc))
            return False
        if not renamed:
            await self._message("error", "Не удалось переименовать портфель.")
            return False
        self._update_status()
        await self._message("info", f"Портфель переименован в «{name.strip()}».")
        return True

    # ------------------------------------------------------------------
    # commands: portfolios

    async def cmd_portfolios(self, parsed: ParsedCommand) -> None:
        del parsed
        self.push_screen(
            PortfolioPicker(self.portfolios.list(), current_id=self._active_portfolio().id),
            self._on_portfolio_action,
        )

    async def cmd_portfolio(self, parsed: ParsedCommand) -> None:
        subcommands = find_command("/portfolio")
        known = subcommands.subcommands if subcommands is not None else ()
        subcommand = parsed.args[0].lower() if parsed.args else "show"
        if subcommand not in known:
            # ``/portfolio <name>`` is the quick switch; subcommands win on a
            # collision because create/rename refuse reserved names anyway.
            text = " ".join(parsed.args)
            portfolio = self.portfolios.find(text)
            if portfolio is None:
                await self._message(
                    "error", f"Портфель не найден: {text}. /portfolios — список."
                )
                return
            await self._switch_portfolio(portfolio)
            return
        handler = getattr(self, f"_portfolio_cmd_{subcommand}")
        await handler(parsed.args[1:])

    async def _portfolio_cmd_show(self, args: list[str]) -> None:
        del args
        active = self._active_portfolio()
        rows = [
            ["имя", active.name],
            ["id", active.id],
            ["тикеров", str(len(active.tickers))],
            [
                "защита",
                "default: нельзя удалить, переименовать или изменить состав"
                if active.is_default
                else "обычный портфель",
            ],
            ["обновлён", active.updated_at.astimezone().strftime("%d.%m %H:%M")],
            ["состав", ", ".join(active.tickers)],
        ]
        await self._add_entry(
            table_entry(f"Портфель «{active.name}»", rows, headers=("Поле", "Значение"))
        )

    async def _portfolio_cmd_use(self, args: list[str]) -> None:
        if not args:
            await self._message("error", "Использование: /portfolio use <name>")
            return
        text = " ".join(args)
        portfolio = self.portfolios.find(text)
        if portfolio is None:
            await self._message("error", f"Портфель не найден: {text}. /portfolios — список.")
            return
        await self._switch_portfolio(portfolio)

    async def _portfolio_cmd_new(self, args: list[str]) -> None:
        name = args[0] if args else ""
        tickers = tuple(args[1:]) if len(args) > 1 else ()
        if not tickers:
            # No composition given: ask for it, prefilled with the chosen name.
            self._open_portfolio_form(create=True, name=name, tickers=())
            return
        try:
            portfolio = self.portfolios.create(name or None, tickers)
        except ValueError as exc:
            await self._message("error", str(exc))
            return
        except OSError as exc:
            await self._message("error", f"Не удалось сохранить портфель: {exc}")
            return
        await self._switch_portfolio(portfolio, created=True)

    async def _portfolio_cmd_edit(self, args: list[str]) -> None:
        target = self.portfolios.find(" ".join(args)) if args else self._active_portfolio()
        if target is None:
            await self._message("error", f"Портфель не найден: {' '.join(args)}.")
            return
        if target.is_default:
            await self._message(
                "warn",
                "Портфель default защищён: его нельзя переименовать или изменить состав. "
                "Создайте новый: /portfolio new <имя>.",
            )
            return
        self._open_portfolio_form(
            create=False,
            name=target.name,
            tickers=target.tickers,
            portfolio_id=target.id,
        )

    async def _portfolio_cmd_rename(self, args: list[str]) -> None:
        if not args:
            await self._message("error", "Использование: /portfolio rename <новое имя>")
            return
        active = self._active_portfolio()
        if active.is_default:
            await self._message(
                "warn", "Портфель default защищён: его нельзя переименовать."
            )
            return
        await self._rename_portfolio(active.id, " ".join(args))

    async def _portfolio_cmd_add(self, args: list[str]) -> None:
        await self._mutate_portfolio_tickers("add", args)

    async def _portfolio_cmd_remove(self, args: list[str]) -> None:
        await self._mutate_portfolio_tickers("remove", args)

    async def _mutate_portfolio_tickers(self, action: str, args: list[str]) -> None:
        if not args:
            await self._message("error", f"Использование: /portfolio {action} <TICKER…>")
            return
        active = self._active_portfolio()
        if active.is_default:
            await self._message(
                "warn",
                "Портфель default защищён: его состав менять нельзя. "
                "Создайте новый: /portfolio new <имя>.",
            )
            return
        try:
            changed = (
                self.portfolios.add(active.id, args)
                if action == "add"
                else self.portfolios.remove(active.id, args)
            )
        except ValueError as exc:
            await self._message("error", str(exc))
            return
        updated = self.portfolios.get(active.id)
        if not changed or updated is None:
            await self._message("info", "Состав портфеля не изменился.")
            return
        self._update_status()
        await self._message(
            "info", f"Портфель «{updated.name}»: {len(updated.tickers)} тикеров."
        )

    # ------------------------------------------------------------------
    # commands: experiments and parameters

    async def cmd_experiment(self, parsed: ParsedCommand) -> None:
        if parsed.args:
            await self._select_experiment(parsed.args[0])
            return
        current = self.chats.current
        self.push_screen(
            ExperimentPicker(
                self.experiments,
                current_id=current.experiment_id if current else None,
            ),
            self._on_experiment_pick,
        )

    async def cmd_experiment_shortcut(self, parsed: ParsedCommand) -> None:
        if parsed.command is None:
            return
        await self._select_experiment(parsed.command.name)

    async def cmd_params(self, parsed: ParsedCommand) -> None:
        chat = self.chats.current
        if chat is None:
            return
        subcommand = parsed.args[0].lower() if parsed.args else ""
        if subcommand == "show":
            active = self._active_portfolio()
            await self._add_entry(
                table_entry(
                    "Параметры",
                    params_table_rows(
                        chat.experiment_id,
                        chat.sample,
                        chat.params,
                        portfolio=f"{active.name} ({len(active.tickers)} тикеров)",
                    ),
                    headers=("Параметр", "Значение"),
                )
            )
            return
        if subcommand == "reset":
            chat.sample, chat.params = defaults(chat.experiment_id)
            self.chats.touch()
            await self._message("info", "Параметры сброшены к значениям каталога.")
            return
        if subcommand == "set":
            if len(parsed.args) < 3:
                await self._message("error", "Использование: /params set <key> <value>")
                return
            await self._apply_set(parsed.args[1], " ".join(parsed.args[2:]))
            return
        if subcommand and subcommand not in {"show", "reset", "set"}:
            await self._message("error", "Использование: /params [show|reset|set <key> <value>]")
            return
        self.push_screen(
            ParamFormScreen(
                chat.experiment_id,
                chat.sample,
                chat.params,
                ticker_options=self._tickers(),
            ),
            self._on_params_saved,
        )

    async def _on_params_saved(
        self,
        result: tuple[dict[str, Any], dict[str, Any]] | None,
    ) -> None:
        if result is None:
            self._refocus()
            return
        chat = self.chats.current
        if chat is None:
            return
        sample, params = result
        chat.sample = sample
        chat.params = params
        self.chats.touch()
        await self._message("info", "Параметры обновлены. /run — запустить.")
        self._refocus()

    async def cmd_set(self, parsed: ParsedCommand) -> None:
        if len(parsed.args) < 2:
            await self._message("error", "Использование: /set <key> <value>")
            return
        await self._apply_set(parsed.args[0], " ".join(parsed.args[1:]))

    async def _apply_set(self, key: str, raw: str) -> None:
        chat = self.chats.current
        if chat is None:
            return
        key = key.strip().lower()
        resolved = split_key(key, chat.experiment_id)
        if resolved is None:
            suggestion = suggest_key(key, chat.experiment_id)
            message = f"Неизвестный параметр: {key}."
            if suggestion:
                message += f" Возможно, {suggestion}."
            await self._message("error", message)
            return
        section, name = resolved
        spec = (
            sample_field_by_name(name)
            if section == "sample"
            else field_by_name(chat.experiment_id, name)
        )
        if spec is None:
            await self._message("error", f"Неизвестный параметр: {key}.")
            return
        value, error = parse_field(spec, raw)
        if error:
            await self._message("error", error)
            return
        if section == "sample":
            candidate = dict(chat.sample)
            candidate[name] = value
            try:
                resolve_period(candidate)
            except ValueError as exc:
                await self._message("error", str(exc))
                return
        target = chat.sample if section == "sample" else chat.params
        target[name] = value
        self.chats.touch()
        await self._message("info", f"{key} = {format_value(value)}")

    # ------------------------------------------------------------------
    # commands: runs

    async def _resolve_experiment_arg(self, parsed: ParsedCommand) -> str | None:
        if not parsed.args:
            return self.chats.current.experiment_id if self.chats.current else None
        resolved = self._experiment_id(parsed.args[0])
        if resolved is None:
            await self._message("error", f"Неизвестный эксперимент: {parsed.args[0]}.")
            return None
        if resolved != (self.chats.current.experiment_id if self.chats.current else None):
            if not await self._select_experiment(resolved):
                return None
        return resolved

    async def cmd_run(self, parsed: ParsedCommand) -> None:
        experiment_id = await self._resolve_experiment_arg(parsed)
        if experiment_id is not None:
            await self._start_run(experiment_id, None)

    async def cmd_demo(self, parsed: ParsedCommand) -> None:
        experiment_id = await self._resolve_experiment_arg(parsed)
        if experiment_id is not None:
            await self._start_run(experiment_id, "demo")

    async def cmd_stop(self, parsed: ParsedCommand) -> None:
        chat = self.chats.current
        if parsed.args:
            run, error = self.run_controller.find(parsed.args[0])
            if error or run is None:
                await self._message("error", error or "Прогон не найден.")
                return
            if run.is_terminal:
                await self._message("warn", f"Прогон #{run.id[:8]} уже завершён.")
                return
            if run.id in self.run_controller.cancel_requested_ids:
                await self._message("info", "Отмена уже запрошена.")
                return
            was_queued = run.status == QUEUED
            if not self.run_controller.cancel(run.id):
                await self._message("warn", "Не удалось отменить: прогон уже завершается.")
                return
            refreshed = self.run_controller.get(run.id) or run
            if was_queued:
                await self._message("info", f"Прогон #{refreshed.id[:8]} отменён до запуска.")
            else:
                self._mark_cancelling(refreshed)
            return
        if chat is None:
            return
        active = self.run_controller.active()
        if active is not None and active.chat_id == chat.id:
            if active.id in self.run_controller.cancel_requested_ids:
                await self._message("info", "Отмена уже запрошена.")
                return
            if self.run_controller.cancel(active.id):
                self._mark_cancelling(active)
            else:
                await self._message("warn", "Не удалось запросить отмену: прогон уже завершается.")
            return
        queued = self.run_controller.queued_for(chat.id)
        if queued:
            canceled = [run for run in queued if self.run_controller.cancel(run.id)]
            if canceled:
                await self._message("info", f"Отменено до запуска: {len(canceled)}.")
            else:
                await self._message("warn", "Не удалось отменить прогоны в очереди.")
            self._update_status()
            return
        if active is not None:
            await self._message("warn", "В этом чате нет прогонов; активен прогон другого чата.")
        else:
            await self._message("warn", "Активного прогона нет.")

    async def cmd_history(self, parsed: ParsedCommand) -> None:
        experiment = parsed.flags.get("experiment")
        status = parsed.flags.get("status")
        mode = parsed.flags.get("mode")
        if experiment is True or status is True or mode is True:
            await self._message(
                "error",
                "История: --experiment, --status и --mode требуют значения.",
            )
            return
        experiment_id = None
        if isinstance(experiment, str):
            experiment_id = self._experiment_id(experiment)
            if experiment_id is None:
                await self._message("error", f"Неизвестный эксперимент: {experiment}.")
                return
        status_value = str(status).strip().lower() if isinstance(status, str) else None
        if status_value is not None and status_value not in {
            "queued",
            "preparing_sample",
            "running",
            "done",
            "error",
            "canceled",
        }:
            await self._message("error", f"Неизвестный статус: {status_value}.")
            return
        mode_value = str(mode).strip().lower() if isinstance(mode, str) else None
        if mode_value is not None and mode_value not in {"live", "demo"}:
            await self._message("error", f"Неизвестный режим: {mode_value}. Доступно: live, demo.")
            return
        runs = self.run_controller.history(limit=200, experiment=experiment_id, status=status_value)
        if mode_value is not None:
            runs = [run for run in runs if run.mode == mode_value]
        filters = []
        if experiment_id:
            filters.append(f"experiment={experiment_id}")
        if status_value:
            filters.append(f"status={status_value}")
        if mode_value:
            filters.append(f"mode={mode_value}")
        self.push_screen(
            HistoryScreen(
                runs,
                filters=" · ".join(filters),
                experiments={str(item["id"]): str(item["title"]) for item in self.experiments},
            ),
            self._on_history_pick,
        )

    async def _on_history_pick(self, run_id: str | None) -> None:
        if run_id:
            run = self.service.get(run_id)
            if run is None:
                await self._message("error", "Прогон не найден.")
                return
            await self._ensure_run_entry(run.id)
        self._refocus()

    async def _ensure_run_entry(self, run_id: str, *, charts: bool = False) -> None:
        chat = self.chats.current
        if chat is None:
            return
        for index, entry in enumerate(chat.entries):
            if entry.kind == "run" and entry.run_id == run_id:
                run = self.service.get(run_id)
                if run is not None and not run.is_terminal:
                    self.run_controller.watch(run)
                if charts:
                    self._forced_charts.add(run_id)
                    card = self._card_for(run_id)
                    if card is not None:
                        card.set_force_charts(True)
                widget = self.query_one(Transcript).scroll_to_entry(index)
                if widget is not None:
                    widget.scroll_visible(animate=False, top=True)
                return
        run = self.service.get(run_id)
        if run is None:
            await self._message("error", "Прогон не найден.")
            return
        await self._add_entry(run_entry(run.id, run.mode))
        if not run.is_terminal:
            self.run_controller.watch(run)
        if charts:
            self._forced_charts.add(run_id)
            card = self._card_for(run_id)
            if card is not None:
                card.set_force_charts(True)

    def _last_run_id(self) -> str | None:
        if self.run_controller.last_id:
            return self.run_controller.last_id
        chat = self.chats.current
        if chat is not None:
            for entry in reversed(chat.entries):
                if entry.kind == "run" and entry.run_id:
                    return entry.run_id
        return None

    def _last_chat_run_id(self) -> str | None:
        """The newest run that belongs to the open chat, not another session."""
        chat = self.chats.current
        if chat is None:
            return None
        for entry in reversed(chat.entries):
            if entry.kind == "run" and entry.run_id:
                return entry.run_id
        return None

    async def _open_run_command(self, parsed: ParsedCommand, *, charts: bool) -> None:
        value = parsed.args[0] if parsed.args else None
        if value is None:
            run_id = self._last_run_id()
            if run_id is None:
                await self._message("warn", "Прогонов пока нет.")
                return
        else:
            run, error = self.run_controller.find(value)
            if error or run is None:
                await self._message("error", error or "Прогон не найден.")
                return
            run_id = run.id
        await self._ensure_run_entry(run_id, charts=charts)

    async def cmd_open(self, parsed: ParsedCommand) -> None:
        await self._open_run_command(parsed, charts=False)

    async def cmd_summary(self, parsed: ParsedCommand) -> None:
        await self._open_run_command(parsed, charts=False)

    async def cmd_charts(self, parsed: ParsedCommand) -> None:
        await self._open_run_command(parsed, charts=True)

    async def cmd_copy(self, parsed: ParsedCommand) -> None:
        if parsed.args:
            await self._message("error", "Использование: /copy")
            return
        run_id = self._last_chat_run_id()
        if run_id is None:
            await self._message("error", "В этом чате ещё нет прогонов.")
            return
        run = self.service.get(run_id)
        if run is None:
            await self._message("error", "Прогон не найден.")
            return
        lines = summary_lines(run.summary)
        if not lines:
            await self._message(
                "warn",
                f"У прогона #{run_id[:8]} нет результатов ({status_label(run.status)}).",
            )
            return
        self.copy_to_clipboard("\n".join(lines))
        # Copying is not a chat event: a transient toast is enough.
        self.notify(f"Результаты прогона #{run_id[:8]} скопированы", timeout=2)

    async def cmd_clone(self, parsed: ParsedCommand) -> None:
        if not parsed.args:
            await self._message("error", "Использование: /clone <id>")
            return
        run, error = self.run_controller.find(parsed.args[0])
        if error or run is None:
            await self._message("error", error or "Прогон не найден.")
            return
        chat = self.chats.current
        if chat is None:
            return
        sample_defaults, param_defaults = defaults(run.experiment)
        chat.experiment_id = run.experiment
        # The portfolio snapshot lives in Run.sample, not in the chat context:
        # only the chat's portfolio_id points at it, and the sample key is
        # dropped here so a cloned chat cannot carry a stale snapshot.
        chat.sample = {
            **sample_defaults,
            **{
                key: value
                for key, value in (run.sample or {}).items()
                if key in sample_defaults
            },
        }
        chat.params = {**param_defaults, **run.params}
        raw_portfolio = (run.sample or {}).get("portfolio")
        snapshot = raw_portfolio if isinstance(raw_portfolio, dict) else {}
        requested_id = str(snapshot.get("id") or "").strip()
        restored = self.portfolios.get(requested_id) if requested_id else None
        if restored is not None:
            chat.portfolio_id = restored.id
        else:
            chat.portfolio_id = DEFAULT_PORTFOLIO_ID
            if requested_id:
                await self._message(
                    "warn",
                    f"Портфель «{snapshot.get('name') or requested_id}» не найден: "
                    "выбран default.",
                )
        self.chats.touch()
        await self._add_entry(experiment_entry(run.experiment, chat.params))
        await self._message(
            "info",
            f"Контекст чата загружен из прогона #{run.id[:8]}: {run.experiment}.",
        )
        self._update_status()

    # ------------------------------------------------------------------
    # commands: view and system

    async def cmd_settings(self, parsed: ParsedCommand) -> None:
        if parsed.args:
            section = parsed.args[0].lower()
            if section == "output":
                if len(parsed.args) < 2:
                    await self._message("error", "Использование: /settings output data|charts|save")
                    return
                await self._set_output_mode(parsed.args[1])
                return
            if section == "theme":
                if len(parsed.args) < 2:
                    await self._message("error", "Использование: /settings theme <name>")
                    return
                await self._apply_theme(parsed.args[1])
                return
            await self._message("error", "Использование: /settings [output data|charts|save]")
            return
        self._open_settings()

    def _open_settings(self, *, focus: str = "output") -> None:
        self.push_screen(
            SettingsScreen(
                output_mode=self.settings.output_mode,
                theme=display_theme(self.theme),
                focus=focus,
            ),
            self._refocus,
        )

    # ------------------------------------------------------------------
    # settings application
    #
    # The settings screen runs synchronously and autosaves: it cannot await a
    # message being added to the feed. These ``*_now`` methods do the real
    # work; the async wrappers only add user-facing messages for commands.

    def set_output_mode_now(self, mode: str) -> bool:
        cleaned = mode.strip().lower()
        if cleaned not in OUTPUT_MODES:
            return False
        self.settings.output_mode = cleaned
        try:
            self.settings_store.save(self.settings)
        except OSError:
            logger.warning("Could not persist TUI settings", exc_info=True)
        if cleaned != "charts":
            # Only "charts" shows charts automatically; the other modes are
            # authoritative and hide charts even after an explicit /charts.
            self._forced_charts.clear()
        transcript = self.safe_query(Transcript)
        if transcript is not None:
            for card in transcript.cards():
                if cleaned != "charts":
                    card.set_force_charts(False)
                card.set_output_mode(cleaned)
        self._update_status()
        return True

    def set_theme_now(self, name: str) -> bool:
        cleaned = name.strip().lower()
        valid = set(THEME_CHOICES) | set(theme_choices())
        if cleaned not in valid:
            return False
        self.theme = normalize_theme(cleaned)
        self.settings.theme = cleaned
        try:
            self.settings_store.save(self.settings)
        except OSError:
            logger.warning("Could not persist TUI settings", exc_info=True)
        self._update_status()
        return True

    async def _set_output_mode(self, mode: str, *, quiet: bool = False) -> None:
        if not self.set_output_mode_now(mode):
            await self._message("error", "Режим вывода: data, charts или save.")
            return
        if not quiet:
            await self._message("info", f"Режим вывода: {self.settings.output_mode}.")

    def copy_results_path(self, path: str | Path) -> None:
        """Copy the results-folder path from a link click to the clipboard."""
        target = str(path)
        self.copy_to_clipboard(target)
        self.notify("Ссылка на папку скопирована", timeout=2)

    async def _apply_theme(self, name: str, *, quiet: bool = False) -> None:
        if not self.set_theme_now(name):
            await self._message(
                "error",
                f"Неизвестная тема: {name}. Доступно: {', '.join(THEME_CHOICES)}.",
            )
            return
        if not quiet:
            await self._message("info", f"Тема: {self.settings.theme}.")

    async def cmd_theme(self, parsed: ParsedCommand) -> None:
        if parsed.args:
            if parsed.args[0].lower() == "status":
                await self._add_entry(
                    table_entry(
                        "Тема",
                        [
                            ["текущая", self.theme],
                            ["сохранённая", self.settings.theme],
                            ["TINVEST_TUI_THEME", os.getenv("TINVEST_TUI_THEME", "") or "—"],
                        ],
                        headers=("Поле", "Значение"),
                    )
                )
                return
            await self._apply_theme(parsed.args[0])
            return
        self._open_settings(focus="theme")

    async def cmd_search(self, parsed: ParsedCommand) -> None:
        initial = " ".join(parsed.args)
        self.push_screen(SearchScreen(self._searcher, initial=initial), self._on_search_result)

    async def cmd_log(self, parsed: ParsedCommand) -> None:
        if parsed.args and parsed.args[0].lower() == "clear":
            self._log_lines.clear()
            await self._message("info", "Лог очищен.")
            return
        self.push_screen(LogScreen(list(self._log_lines)), self._refocus)

    async def cmd_status(self, parsed: ParsedCommand) -> None:
        del parsed
        chat = self.chats.current
        if chat is None:
            return
        active = self.run_controller.active()
        active_for_chat = self.run_controller.active_for(chat.id)
        queued_for_chat = self.run_controller.queued_for(chat.id)
        portfolio = self._active_portfolio()
        rows = [
            ["чат", f"{chat.name} ({chat.id[:8]})"],
            ["эксперимент", chat.experiment_id],
            ["портфель", f"{portfolio.name} ({len(portfolio.tickers)} тикеров)"],
            ["портфелей", str(len(self.portfolios.list()))],
            ["выборка", ", ".join(f"{key}={value}" for key, value in chat.sample.items())],
            ["параметры", ", ".join(f"{key}={value}" for key, value in chat.params.items())],
            [
                "прогон",
                f"#{active.id[:8]} · {status_label(active.status)}" if active else "нет",
            ],
            [
                "прогон чата",
                f"#{active_for_chat.id[:8]} · {status_label(active_for_chat.status)}"
                if active_for_chat
                else "нет",
            ],
            [
                "в очереди чата",
                ", ".join(f"#{run.id[:8]} {run.experiment}" for run in queued_for_chat)
                or "нет",
            ],
            ["режим по умолчанию", self.default_mode],
            ["вывод", self.settings.output_mode],
            ["тема", self.theme],
            ["токен", "задан" if self.token else "не задан"],
            ["записей в ленте", str(len(chat.entries))],
        ]
        await self._add_entry(table_entry("Состояние", rows, headers=("Поле", "Значение")))

    async def cmd_doctor(self, parsed: ParsedCommand) -> None:
        del parsed
        checks: list[list[str]] = []
        checks.append(["токен", "задан" if self.token else "не задан (нужен для live)"])
        checks.append(["каталог состояния", str(self.state_dir)])
        checks.append(["каталог состояния доступен", "да" if os.access(self.state_dir, os.W_OK) else "нет"])
        try:
            labels = [status_label(run.status) for run in self.service.list(limit=5)]
            checks.append(["прогонов в истории", str(len(self.service.list(limit=None)))])
            checks.append(["последние прогоны", ", ".join(labels) if labels else "—"])
        except Exception as exc:  # noqa: BLE001 — /doctor reports any store failure
            checks.append(["история прогонов", f"ошибка чтения: {exc}"])
        checks.append(["чатов", str(len(self.chat_store.list()))])
        try:
            store = self.portfolios.store
            intact = store.default_is_intact()
            canon = self.portfolios.ensure_default()
            checks.append(["портфелей", str(len(self.portfolios.list()))])
            checks.append(
                [
                    "портфель default",
                    f"на месте ({len(canon.tickers)} тикеров)"
                    if intact
                    else "восстановлен из канона",
                ]
            )
            checks.append(
                [
                    "каталог портфелей",
                    f"{store.root} ({'есть' if store.root.is_dir() else 'нет'})",
                ]
            )
        except Exception as exc:  # noqa: BLE001 — doctor reports, never fails
            checks.append(["портфели", f"ошибка: {exc}"])
        try:
            checks.append(["Textual", importlib.metadata.version("textual")])
        except importlib.metadata.PackageNotFoundError:
            checks.append(["Textual", "не установлен"])
        try:
            options = self._tickers()
            if self._ticker_catalog_error is not None:
                checks.append(
                    ["каталог бумаг", f"недоступен: {self._ticker_catalog_error}"]
                )
            else:
                checks.append(
                    ["каталог бумаг", f"ClickHouse: {len(options)} включённых тикеров"]
                )
        except Exception as exc:  # noqa: BLE001 — doctor reports, never fails
            checks.append(["каталог бумаг", f"ошибка: {exc}"])
        checks.append(["легенда графиков", "ASCII" if is_ascii() else "Unicode"])
        checks.append(["NO_COLOR", "да" if os.getenv("NO_COLOR") else "нет"])
        await self._add_entry(table_entry("Проверка окружения", checks, headers=("Проверка", "Значение")))

    async def cmd_help(self, parsed: ParsedCommand) -> None:
        del parsed
        self.push_screen(HelpScreen(), self._refocus)

    async def cmd_quit(self, parsed: ParsedCommand) -> None:
        del parsed
        self._confirm_exit()

    # ------------------------------------------------------------------
    # helpers

    def _tickers(self) -> tuple[tuple[str, str], ...]:
        if self._ticker_options is None:
            try:
                self._ticker_options = _load_ticker_options()
                self._ticker_catalog_error = None
            except Exception as exc:  # noqa: BLE001 — the picker is optional
                # Do not cache an empty list: the catalog may come back, and an
                # empty picker would lie about a broken store.
                self._ticker_catalog_error = str(exc) or exc.__class__.__name__
                logger.warning("Ticker catalog unavailable: %s", exc)
                return ()
        return tuple(
            (str(item.get("ticker")), str(item.get("name") or "")) for item in self._ticker_options
        )
