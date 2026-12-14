"""Portfolio switcher: Enter switch, n new, r rename, e edit, d delete twice."""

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

from tinvest.portfolios.models import Portfolio
from tinvest.tui.theme import is_ascii


@dataclass(frozen=True)
class PortfolioAction:
    """What the picker wants the app to do."""

    kind: str  # switch | new | rename | edit | delete
    portfolio_id: str | None = None
    name: str | None = None
    tickers: tuple[str, ...] | None = None


def portfolio_row(portfolio: Portfolio, *, current_id: str | None) -> Text:
    """One picker line: marker, name, size, protection, last change."""
    marker = ("● " if not is_ascii() else "* ") if portfolio.id == current_id else "  "
    stamp = portfolio.updated_at.astimezone().strftime("%d.%m %H:%M")
    parts = [f"{marker}{portfolio.name}", f"{len(portfolio.tickers)} тикеров"]
    if portfolio.is_default:
        parts.append("защищён")
    parts.append(stamp)
    return Text(" · ".join(parts))


class PortfolioPicker(ModalScreen[PortfolioAction | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("n", "new_portfolio", "Новый"),
        Binding("r", "rename", "Имя"),
        Binding("e", "edit", "Состав"),
        Binding("d", "delete", "Удалить"),
    ]

    DEFAULT_CSS = """
    PortfolioPicker {
        align: center middle;
        background: $background 60%;
    }
    PortfolioPicker > #portfolios-box {
        width: 84;
        max-width: 95%;
        height: auto;
        max-height: 85%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    PortfolioPicker OptionList {
        height: auto;
        max-height: 10;
        background: $surface;
    }
    PortfolioPicker #portfolio-preview {
        height: auto;
        max-height: 5;
        color: $text-muted;
        margin-top: 1;
    }
    PortfolioPicker #portfolio-name-input {
        margin-top: 1;
    }
    PortfolioPicker #portfolios-hint {
        height: 2;
        color: $text-muted;
    }
    """

    BROWSE_HINT = "Enter — выбрать · n — новый · r — имя · e — состав · d — удалить · Esc"

    def __init__(
        self,
        portfolios: list[Portfolio],
        *,
        current_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.portfolios = portfolios
        self.current_id = current_id
        self._pending_delete: str | None = None
        self._mode = "browse"

    def compose(self) -> ComposeResult:
        with Vertical(id="portfolios-box"):
            yield OptionList(id="portfolio-options")
            yield Static("", id="portfolio-preview")
            yield Input(placeholder="Имя портфеля (Enter — применить)", id="portfolio-name-input")
            yield Static("", id="portfolios-hint")

    def on_mount(self) -> None:
        options = self.query_one("#portfolio-options", OptionList)
        highlighted = 0
        for index, portfolio in enumerate(self.portfolios):
            options.add_option(
                Option(portfolio_row(portfolio, current_id=self.current_id), id=portfolio.id)
            )
            if portfolio.id == self.current_id:
                highlighted = index
        options.highlighted = highlighted
        options.focus()
        self.query_one("#portfolio-name-input", Input).display = False
        self._hint(self.BROWSE_HINT)
        self._update_preview(self._highlighted_id())

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        event.stop()
        self._update_preview(str(event.option.id) if event.option.id is not None else None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.id is not None:
            self.dismiss(PortfolioAction("switch", portfolio_id=str(event.option.id)))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        name = event.value.strip()
        if self._mode == "new":
            self.dismiss(PortfolioAction("new", name=name or None))
            return
        if self._mode == "rename":
            portfolio_id = self._highlighted_id()
            if portfolio_id is None or not name:
                return
            self.dismiss(PortfolioAction("rename", portfolio_id=portfolio_id, name=name))

    def action_new_portfolio(self) -> None:
        self._mode = "new"
        field = self.query_one("#portfolio-name-input", Input)
        field.display = True
        field.value = ""
        field.placeholder = "Имя нового портфеля (пусто — portfolio-N)"
        field.focus()
        self._hint("Введите имя и нажмите Enter; дальше откроется форма состава. Esc — назад")

    def action_rename(self) -> None:
        portfolio_id = self._highlighted_id()
        portfolio = self._portfolio(portfolio_id)
        if portfolio is None:
            return
        if portfolio.is_default:
            self._hint("Портфель default защищён: его нельзя переименовать.")
            self._pending_delete = None
            return
        self._mode = "rename"
        field = self.query_one("#portfolio-name-input", Input)
        field.display = True
        field.value = portfolio.name
        field.placeholder = "Новое имя портфеля"
        field.focus()
        self._hint("Введите имя и нажмите Enter; Esc — назад")

    def action_edit(self) -> None:
        portfolio = self._portfolio(self._highlighted_id())
        if portfolio is None:
            return
        if portfolio.is_default:
            self._hint("Портфель default защищён: его состав изменить нельзя.")
            return
        self.dismiss(PortfolioAction("edit", portfolio_id=portfolio.id))

    def action_delete(self) -> None:
        portfolio = self._portfolio(self._highlighted_id())
        if portfolio is None:
            return
        if portfolio.is_default:
            self._hint("Портфель default защищён: удалить его нельзя.")
            self._pending_delete = None
            return
        if portfolio.id == self.current_id:
            self._hint("Нельзя удалить активный портфель: сначала переключитесь.")
            self._pending_delete = None
            return
        if self._pending_delete == portfolio.id:
            self.dismiss(PortfolioAction("delete", portfolio_id=portfolio.id))
            return
        self._pending_delete = portfolio.id
        self._hint("Нажмите d ещё раз, чтобы удалить портфель. Это необратимо.")

    def action_cancel(self) -> None:
        if self._mode != "browse":
            self._back_to_browse()
            return
        self.dismiss(None)

    def _back_to_browse(self) -> None:
        self._mode = "browse"
        self.query_one("#portfolio-name-input", Input).display = False
        self.query_one("#portfolio-options", OptionList).focus()
        self._hint(self.BROWSE_HINT)

    def _portfolio(self, portfolio_id: str | None) -> Portfolio | None:
        if portfolio_id is None:
            return None
        return next((item for item in self.portfolios if item.id == portfolio_id), None)

    def _highlighted_id(self) -> str | None:
        options = self.query_one("#portfolio-options", OptionList)
        if options.highlighted is None:
            return None
        option = options.get_option_at_index(options.highlighted)
        return str(option.id) if option.id is not None else None

    def _update_preview(self, portfolio_id: str | None) -> None:
        portfolio = self._portfolio(portfolio_id)
        preview = self.query_one("#portfolio-preview", Static)
        if portfolio is None:
            preview.update(Text(""))
            return
        preview.update(Text(", ".join(portfolio.tickers), style="dim"))

    def _hint(self, message: str) -> None:
        self.query_one("#portfolios-hint", Static).update(Text(message))
