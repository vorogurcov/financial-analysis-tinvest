"""Modal form for a portfolio: one name field and one tickers field.

A portfolio is small enough to edit in one screen, and the live preview shows
exactly what will be saved (normalized, de-duplicated, ordered), so the user
never has to guess how ``sber, GAZP`` is interpreted.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, TextArea

from tinvest.portfolios.models import (
    MAX_PORTFOLIO_TICKERS,
    normalize_tickers,
    validate_name,
    validate_tickers,
)


class PortfolioFormScreen(ModalScreen[tuple[str, tuple[str, ...]] | None]):
    """Returns ``(name, tickers)``; an empty name means "auto-name me"."""

    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    DEFAULT_CSS = """
    PortfolioFormScreen {
        align: center middle;
        background: $background 60%;
    }
    PortfolioFormScreen > #pf-box {
        width: 90;
        max-width: 95%;
        height: auto;
        max-height: 95%;
        border: thick $accent;
        background: $surface;
        padding: 1 2;
    }
    PortfolioFormScreen #pf-title {
        height: auto;
        margin-bottom: 1;
    }
    PortfolioFormScreen .pf-label {
        margin-top: 1;
        color: $text-muted;
    }
    PortfolioFormScreen #pf-name {
        margin-bottom: 0;
    }
    PortfolioFormScreen #pf-tickers {
        height: 6;
        border: tall $accent 40%;
    }
    PortfolioFormScreen #pf-preview {
        height: auto;
        color: $text-muted;
    }
    PortfolioFormScreen #pf-error {
        height: auto;
        color: $error;
    }
    PortfolioFormScreen #pf-buttons {
        height: auto;
        align: right middle;
        margin-top: 1;
    }
    PortfolioFormScreen Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        *,
        title: str = "Портфель",
        name: str = "",
        tickers: Iterable[str] = (),
        create: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.title_text = title
        self.initial_name = name
        self.initial_tickers = tuple(tickers)
        self.create = create

    def compose(self) -> ComposeResult:
        with Vertical(id="pf-box"):
            yield Static(self.title_text, id="pf-title")
            yield Static("Имя портфеля", classes="pf-label")
            yield Input(
                value=self.initial_name,
                placeholder="Пусто — имя по умолчанию (portfolio-N)",
                id="pf-name",
            )
            yield Static("Тикеры (через пробел, запятую или с новой строки)", classes="pf-label")
            yield TextArea(" ".join(self.initial_tickers), id="pf-tickers")
            yield Static("", id="pf-preview")
            yield Static("", id="pf-error")
            with Horizontal(id="pf-buttons"):
                yield Button("Сохранить", id="pf-save", variant="primary")
                yield Button("Отмена", id="pf-cancel")

    def on_mount(self) -> None:
        self._update_preview()
        self.query_one("#pf-name", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter in the name field moves on to the composition, not the save."""
        event.stop()
        self.query_one("#pf-tickers", TextArea).focus()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        event.stop()
        self._update_preview()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "pf-name":
            self._update_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "pf-cancel":
            self.dismiss(None)
            return
        self._save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    # ------------------------------------------------------------------
    # validation

    def _tickers(self) -> tuple[str, ...]:
        return normalize_tickers(self.query_one("#pf-tickers", TextArea).text)

    def _update_preview(self) -> None:
        preview = self.query_one("#pf-preview", Static)
        error = self.query_one("#pf-error", Static)
        tickers = self._tickers()
        try:
            validate_tickers(tickers)
        except ValueError as exc:
            preview.update(f"Будет сохранено: — до {MAX_PORTFOLIO_TICKERS} тикеров")
            error.update(f"✗ {exc}")
            return
        shown = ", ".join(tickers[:12])
        if len(tickers) > 12:
            shown += f" … (+{len(tickers) - 12})"
        preview.update(f"Будет сохранено ({len(tickers)}): {shown}")
        error.update("")

    def _save(self) -> None:
        error = self.query_one("#pf-error", Static)
        raw_name = self.query_one("#pf-name", Input).value
        errors: list[str] = []
        name = ""
        if self.create and not raw_name.strip():
            name = ""
        else:
            try:
                name = validate_name(raw_name)
            except ValueError as exc:
                errors.append(str(exc))
        tickers = self._tickers()
        try:
            validate_tickers(tickers)
        except ValueError as exc:
            errors.append(str(exc))
        if errors:
            error.update("\n".join(f"✗ {message}" for message in errors))
            self.query_one("#pf-tickers", TextArea).focus()
            return
        self.dismiss((name, tickers))
