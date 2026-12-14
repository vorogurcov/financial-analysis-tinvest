"""Session screen: chat switcher with live run status.

Enter switches, ``n`` creates, ``r`` renames, ``d`` twice deletes. The widget is
passive about runs: the app supplies a snapshot and, optionally, a provider for
live refresh.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from tinvest.tui.chats import Chat
from tinvest.tui.controllers.runs import ChatRunState
from tinvest.tui.design.text import Glyphs, clip, duration_between
from tinvest.tui.theme import is_ascii

NAME_WIDTH = 18
EXPERIMENT_WIDTH = 12
STATUS_WIDTH = 26
RECORDS_WIDTH = 11

_HINT = "Enter/→ — открыть · n — новая · r — переименовать · d — удалить · Esc"


@dataclass(frozen=True)
class ChatAction:
    kind: str  # switch | new | rename | delete
    chat_id: str | None = None
    name: str | None = None


class ChatPicker(ModalScreen[ChatAction | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("right", "select", "Открыть", show=False),
        Binding("n", "new_chat", "Новый"),
        Binding("r", "rename", "Переименовать"),
        Binding("d", "delete", "Удалить"),
    ]

    DEFAULT_CSS = """
    ChatPicker {
        align: center middle;
        background: $background 60%;
    }
    ChatPicker > #chats-box {
        width: 100;
        max-width: 95%;
        height: auto;
        max-height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    ChatPicker OptionList {
        height: auto;
        max-height: 14;
        background: $surface;
    }
    ChatPicker #chat-name-input {
        margin-top: 1;
    }
    ChatPicker #chats-hint {
        height: 2;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        chats: list[Chat],
        *,
        current_id: str | None = None,
        runs_by_chat: Mapping[str, ChatRunState] | None = None,
        state_provider: Callable[[], Mapping[str, ChatRunState]] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.chats = chats
        self.current_id = current_id
        self._runs_by_chat = dict(runs_by_chat or {})
        self._state_provider = state_provider
        self._pending_delete: str | None = None
        self._mode = "browse"
        self._refresh_timer: Any = None
        self._rendered: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="chats-box"):
            yield OptionList(id="chat-options")
            yield Input(placeholder="Имя чата (Enter — применить)", id="chat-name-input")
            yield Static("", id="chats-hint")

    def on_mount(self) -> None:
        options = self.query_one("#chat-options", OptionList)
        states = self._states()
        highlighted = 0
        for index, chat in enumerate(self.chats):
            prompt = self._row(chat, states)
            self._rendered.append(prompt.plain)
            options.add_option(Option(prompt, id=chat.id))
            if chat.id == self.current_id:
                highlighted = index
        self.query_one("#chats-box").border_title = "Сессии"
        options.highlighted = highlighted
        options.focus()
        self._hint(_HINT)
        self.query_one("#chat-name-input", Input).display = False
        # Live statuses while the screen is open; stopped in ``on_unmount``.
        if self._state_provider is not None:
            self._refresh_timer = self.set_interval(0.5, self._refresh_rows)

    def on_unmount(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

    # ------------------------------------------------------------------
    # rows

    def _states(self) -> Mapping[str, ChatRunState]:
        if self._state_provider is not None:
            try:
                self._runs_by_chat = dict(self._state_provider())
            except Exception:  # noqa: BLE001 — a store hiccup must not close the screen
                pass
        return self._runs_by_chat

    def _row(self, chat: Chat, states: Mapping[str, ChatRunState]) -> Text:
        state = states.get(chat.id) or ChatRunState()
        ascii_mode = is_ascii()
        glyphs = Glyphs(unicode=not ascii_mode)
        marker = ("> " if ascii_mode else "❯ ") if chat.id == self.current_id else "  "
        name = clip(chat.name, NAME_WIDTH).ljust(NAME_WIDTH)
        experiment = clip(chat.experiment_id, EXPERIMENT_WIDTH).ljust(EXPERIMENT_WIDTH)
        status = self._status_text(state, glyphs, ascii_mode).ljust(STATUS_WIDTH)
        records = f"{len(chat.entries)} записей".ljust(RECORDS_WIDTH)
        stamp = chat.updated_at.astimezone().strftime("%d.%m %H:%M")
        text = Text()
        text.append(marker, style="bold cyan")
        text.append(name + " ")
        text.append(experiment + " ", style="bold")
        text.append(status + " ", style="dim")
        text.append(records, style="dim")
        text.append(stamp, style="dim")
        return text

    def _status_text(self, state: ChatRunState, glyphs: Glyphs, ascii_mode: bool) -> str:
        if state.active is not None:
            run = state.active
            spinner = glyphs.spinner[0]
            elapsed = duration_between(run.started_at, None)
            suffix = f" · в очереди +{state.queued}" if state.queued else ""
            return f"{spinner} {elapsed}{suffix}"
        if state.queued:
            return f"в очереди +{state.queued}"
        return "-" if ascii_mode else "—"

    def _refresh_rows(self) -> None:
        if self._mode != "browse" or not self.is_mounted:
            return
        try:
            options = self.query_one(OptionList)
        except Exception:  # noqa: BLE001 — the screen may already be closing
            return
        if options.highlighted is None:
            # Never lose the "came from this chat" selection to a re-render.
            options.highlighted = self._current_index()
        states = self._states()
        for index, chat in enumerate(self.chats):
            prompt = self._row(chat, states)
            if index < len(self._rendered) and prompt.plain == self._rendered[index]:
                continue
            if index < len(self._rendered):
                self._rendered[index] = prompt.plain
            try:
                options.replace_option_prompt_at_index(index, prompt)
            except Exception:  # noqa: BLE001 — the list may be closing
                return

    # ------------------------------------------------------------------
    # actions

    def action_select(self) -> None:
        """``→`` opens the highlighted session, like Enter."""
        if self._mode != "browse":
            return
        chat_id = self._highlighted_id()
        if chat_id is not None:
            self.dismiss(ChatAction("switch", chat_id=chat_id))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id is not None:
            self.dismiss(ChatAction("switch", chat_id=str(event.option.id)))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        name = event.value.strip()
        if not name:
            return
        if self._mode == "rename":
            chat_id = self._highlighted_id()
            if chat_id is None:
                return
            self.dismiss(ChatAction("rename", chat_id=chat_id, name=name))
        elif self._mode == "new":
            self.dismiss(ChatAction("new", name=name))

    def action_new_chat(self) -> None:
        self._mode = "new"
        field = self.query_one("#chat-name-input", Input)
        field.display = True
        field.value = ""
        field.placeholder = "Имя нового чата (пусто — chat-N)"
        field.focus()
        self._hint("Введите имя и нажмите Enter; Esc — назад")

    def action_rename(self) -> None:
        chat_id = self._highlighted_id()
        if chat_id is None:
            return
        chat = next((item for item in self.chats if item.id == chat_id), None)
        if chat is None:
            return
        self._mode = "rename"
        field = self.query_one("#chat-name-input", Input)
        field.display = True
        field.value = chat.name
        field.placeholder = "Новое имя чата"
        field.focus()
        self._hint("Введите имя и нажмите Enter; Esc — назад")

    def action_delete(self) -> None:
        chat_id = self._highlighted_id()
        if chat_id is None:
            return
        if chat_id == self.current_id:
            self._hint("Нельзя удалить открытый чат: сначала переключитесь.")
            self._pending_delete = None
            return
        if self._pending_delete == chat_id:
            self.dismiss(ChatAction("delete", chat_id=chat_id))
            return
        self._pending_delete = chat_id
        self._hint("Нажмите d ещё раз, чтобы удалить чат. Это необратимо.")

    def action_cancel(self) -> None:
        if self._mode != "browse":
            self._back_to_browse()
            return
        self.dismiss(None)

    def _back_to_browse(self) -> None:
        self._mode = "browse"
        field = self.query_one("#chat-name-input", Input)
        field.display = False
        self.query_one("#chat-options", OptionList).focus()
        self._hint(_HINT)

    def _highlighted_id(self) -> str | None:
        options = self.query_one("#chat-options", OptionList)
        if options.highlighted is None:
            return None
        option = options.get_option_at_index(options.highlighted)
        return str(option.id) if option.id is not None else None

    def _current_index(self) -> int:
        for index, chat in enumerate(self.chats):
            if chat.id == self.current_id:
                return index
        return 0

    def _hint(self, message: str) -> None:
        self.query_one("#chats-hint", Static).update(Text(message))
