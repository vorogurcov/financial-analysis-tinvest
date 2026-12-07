"""Chat switcher: Enter switch, n new, r rename, d delete twice."""

from __future__ import annotations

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
from tinvest.tui.theme import is_ascii


@dataclass(frozen=True)
class ChatAction:
    kind: str  # switch | new | rename | delete
    chat_id: str | None = None
    name: str | None = None


class ChatPicker(ModalScreen[ChatAction | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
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
        width: 80;
        max-width: 95%;
        height: auto;
        max-height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    ChatPicker OptionList {
        height: auto;
        max-height: 10;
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

    def __init__(self, chats: list[Chat], *, current_id: str | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.chats = chats
        self.current_id = current_id
        self._pending_delete: str | None = None
        self._mode = "browse"

    def compose(self) -> ComposeResult:
        with Vertical(id="chats-box"):
            yield OptionList(id="chat-options")
            yield Input(placeholder="Имя чата (Enter — применить)", id="chat-name-input")
            yield Static("", id="chats-hint")

    def on_mount(self) -> None:
        options = self.query_one("#chat-options", OptionList)
        highlighted = 0
        for index, chat in enumerate(self.chats):
            marker = ("● " if not is_ascii() else "* ") if chat.id == self.current_id else "  "
            stamp = chat.updated_at.astimezone().strftime("%d.%m %H:%M")
            options.add_option(
                Option(
                    Text(f"{marker}{chat.name}  ·  {len(chat.entries)} записей  ·  {stamp}"),
                    id=chat.id,
                )
            )
            if chat.id == self.current_id:
                highlighted = index
        options.highlighted = highlighted
        options.focus()
        self._hint("Enter — переключить · n — новый · r — переименовать · d — удалить · Esc")
        self.query_one("#chat-name-input", Input).display = False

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
        self._hint("Enter — переключить · n — новый · r — переименовать · d — удалить · Esc")

    def _highlighted_id(self) -> str | None:
        options = self.query_one("#chat-options", OptionList)
        if options.highlighted is None:
            return None
        option = options.get_option_at_index(options.highlighted)
        return str(option.id) if option.id is not None else None

    def _hint(self, message: str) -> None:
        self.query_one("#chats-hint", Static).update(Text(message))
