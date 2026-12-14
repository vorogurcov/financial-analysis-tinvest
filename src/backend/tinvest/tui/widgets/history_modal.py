"""Run history as a table; Enter returns the selected run id."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static

from tinvest.runs.models import Run
from tinvest.tui.design.text import duration_between, mode_label, status_label


class HistoryScreen(ModalScreen[str | None]):
    BINDINGS = [
        Binding("escape", "cancel", "Отмена"),
        Binding("enter", "choose", "Открыть", show=False),
    ]

    DEFAULT_CSS = """
    HistoryScreen {
        align: center middle;
        background: $background 60%;
    }
    HistoryScreen > #history-box {
        width: 95%;
        max-width: 120;
        height: 80%;
        border: thick $accent;
        background: $surface;
        padding: 1 1;
    }
    HistoryScreen DataTable {
        height: 1fr;
    }
    HistoryScreen #history-title {
        height: auto;
        margin-bottom: 1;
        color: $text-muted;
    }
    """

    def __init__(
        self,
        runs: list[Run],
        *,
        filters: str = "",
        experiments: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.runs = runs
        self.filters = filters
        self.experiments = experiments or {}

    def compose(self) -> ComposeResult:
        with Vertical(id="history-box"):
            yield Static(self._title(), id="history-title")
            yield DataTable(id="history-table")

    def on_mount(self) -> None:
        table = self.query_one("#history-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("ID", "Эксперимент", "Режим", "Статус", "Создан", "Длительность")
        for run in self.runs:
            created = run.created_at.astimezone().strftime("%d.%m %H:%M")
            table.add_row(
                run.id[:8],
                self.experiments.get(run.experiment, run.experiment),
                mode_label(run.mode),
                status_label(run.status),
                created,
                duration_between(run.started_at, run.finished_at),
                key=run.id,
            )
        if self.runs:
            table.focus()
        else:
            self.notify("Прогонов по текущим фильтрам нет.", severity="warning")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self._choose()

    def action_choose(self) -> None:
        self._choose()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _choose(self) -> None:
        table = self.query_one("#history-table", DataTable)
        if table.cursor_row is None or not self.runs:
            self.dismiss(None)
            return
        index = min(table.cursor_row, len(self.runs) - 1)
        self.dismiss(self.runs[index].id)

    def _title(self) -> str:
        base = f"История прогонов · {len(self.runs)}"
        if self.filters:
            base += f" · фильтры: {self.filters}"
        base += " · Enter — вставить в ленту · Esc — закрыть"
        return base
