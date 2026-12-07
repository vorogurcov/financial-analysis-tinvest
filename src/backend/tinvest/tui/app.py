"""Textual application for the research workbench."""

from __future__ import annotations

from datetime import datetime
import logging
import threading
import time
from typing import Any

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    OptionList,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.option_list import Option

from tinvest.catalog import list_experiments
from tinvest.runs.models import ERROR, TERMINAL_STATUSES
from tinvest.runs.service import RunService
from tinvest.tui.render import render_summary
from tinvest.tui.widgets.chart_panel import ChartPanel
from tinvest.tui.widgets.form import ParameterForm

_STATUS_LABELS = {
    "queued": "в очереди",
    "preparing_sample": "сборка выборки",
    "running": "расчёт",
    "done": "готово",
    "error": "ошибка",
}


class _LogHandler(logging.Handler):
    def __init__(self, app: "TinvestTui") -> None:
        super().__init__()
        self.app = app

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            if threading.current_thread() is threading.main_thread():
                self.app.write_log(message)
            else:
                self.app.call_from_thread(self.app.write_log, message)
        except Exception:  # noqa: BLE001 — logging must never break the app
            pass


class TinvestTui(App[None]):
    """Single-window workbench: experiments, form, summary, charts, history."""

    TITLE = "Tinvest Research Workbench"
    SUB_TITLE = "TUI"
    ENABLE_COMMAND_PALETTE = True

    CSS = """
    #body {
        height: 1fr;
    }
    #sidebar {
        width: 30;
        border-right: solid $panel;
        padding: 0 1;
    }
    #experiments {
        height: 1fr;
    }
    #main {
        width: 1fr;
    }
    #status {
        height: 3;
        padding: 0 1;
        background: $panel;
        content-align: left middle;
    }
    #tabs {
        height: 1fr;
    }
    #form {
        height: 1fr;
        padding: 0 1;
    }
    #actions {
        height: 3;
        padding: 0 1;
    }
    #run {
        width: 24;
        margin-right: 1;
    }
    #summary-scroll {
        height: 1fr;
        padding: 0 1;
    }
    #chart-panel {
        height: 1fr;
    }
    #chart-list {
        width: 34;
        border-right: solid $panel;
    }
    #chart-scroll {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }
    #history-table {
        height: 1fr;
    }
    #log {
        height: 9;
        border-top: solid $panel;
        padding: 0 1;
    }
    .section {
        margin-top: 1;
        text-style: bold;
        color: $accent;
    }
    .field-label {
        margin-top: 1;
    }
    .field {
        margin-bottom: 0;
    }
    .hint {
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("r", "run", "Запустить"),
        Binding("ctrl+r", "run", "Запустить", show=False, priority=True),
        Binding("f5", "refresh_history", "Обновить историю"),
        Binding("h", "focus_history", "История"),
        Binding("]", "next_chart", "Следующий график"),
        Binding("[", "previous_chart", "Предыдущий график"),
        Binding("ctrl+l", "clear_log", "Очистить лог"),
        Binding("q", "quit", "Выход"),
        Binding("?", "help", "Помощь"),
    ]

    def __init__(
        self,
        *,
        service: RunService,
        token: str | None = None,
        demo: bool = False,
        experiments: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.token = token
        self.demo = demo
        self.experiments = experiments or list_experiments()
        self.current_experiment = self.experiments[0]
        self.current_run = None
        self._run_id: str | None = None
        self._busy = False
        self._started_at: float | None = None
        self._poll_timer = None
        self._log_handler: _LogHandler | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Static("ЭКСПЕРИМЕНТЫ", classes="section")
                yield OptionList(id="experiments")
                yield Static(
                    "r / Ctrl+R — запустить\n"
                    "h — история\n"
                    "[ / ] — графики\n"
                    "Ctrl+P — команды",
                    classes="hint",
                )
            with Vertical(id="main"):
                yield Static("", id="status")
                with TabbedContent(id="tabs"):
                    with TabPane("Параметры", id="params"):
                        yield ParameterForm(self.current_experiment, id="form")
                        with Horizontal(id="actions"):
                            yield Button("Запустить (r)", id="run", variant="primary")
                            yield Button("Сбросить", id="reset")
                    with TabPane("Сводка", id="summary"):
                        with VerticalScroll(id="summary-scroll"):
                            yield Static("Сводка появится после завершения прогона.", id="summary-body")
                    with TabPane("Графики", id="charts"):
                        yield ChartPanel(id="chart-panel")
                    with TabPane("История", id="history"):
                        yield DataTable(id="history-table")
                yield RichLog(id="log", wrap=True, highlight=True, markup=False)
        yield Footer()

    def on_mount(self) -> None:
        options = self.query_one("#experiments", OptionList)
        for index, experiment in enumerate(self.experiments):
            options.add_option(Option(str(experiment["title"]), id=str(experiment["id"])))
        options.highlighted = 0
        table = self.query_one("#history-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("ID", "Эксперимент", "Статус", "Создан", "Длительность")
        self._log_handler = _LogHandler(self)
        self._log_handler.setFormatter(logging.Formatter("%(message)s"))
        root = logging.getLogger("tinvest")
        root.addHandler(self._log_handler)
        root.setLevel(logging.INFO)
        try:
            recovered = self.service.recover()
        except OSError as exc:
            self.write_log(f"Не удалось восстановить историю: {exc}")
        else:
            if recovered:
                self.write_log(f"Закрыто прерванных прогонов: {recovered}")
        self._refresh_history()
        self._update_status()
        self.write_log("Готово. Выберите эксперимент и нажмите r.")

    def on_unmount(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
        if self._log_handler is not None:
            logging.getLogger("tinvest").removeHandler(self._log_handler)

    # ------------------------------------------------------------------
    # events

    async def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "experiments":
            return
        event.stop()
        experiment = self._experiment_by_id(event.option.id)
        if experiment is not None:
            await self._select_experiment(experiment)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "run":
            self.action_run()
        elif event.button.id == "reset":
            await self._reset_form()

    async def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "history-table":
            return
        run_id = str(event.row_key.value)
        await self._open_run(run_id)

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        del event
        if self.query_one(TabbedContent).active == "history":
            self._refresh_history()

    # ------------------------------------------------------------------
    # actions

    def action_run(self) -> None:
        if self._busy:
            self.notify("Уже выполняется прогон. Дождитесь завершения.", severity="warning")
            return
        if not self.demo and not self.token:
            self.notify(
                "TINVEST_TOKEN не задан. Добавьте его в src/backend/.env или запустите --demo.",
                severity="error",
                timeout=10,
            )
            return
        form = self.query_one(ParameterForm)
        sample, params, errors = form.values()
        if errors:
            self.notify("\n".join(errors), severity="error", timeout=10)
            return
        if sample.get("refresh"):
            self.notify(
                "refresh=true: свечи будут обновлены через T-Invest API, это может занять время.",
                severity="warning",
                timeout=8,
            )
        self._busy = True
        self._started_at = time.monotonic()
        self._set_status("queued")
        self.write_log(f"Запуск {self.current_experiment['title']}…")
        self._start_run_worker(sample, params)

    async def action_reset(self) -> None:
        await self._reset_form()
        self.notify("Параметры сброшены.")

    def action_refresh_history(self) -> None:
        self._refresh_history()
        self.notify("История обновлена.")

    def action_focus_history(self) -> None:
        tabs = self.query_one(TabbedContent)
        tabs.active = "history"
        self.query_one("#history-table", DataTable).focus()
        self._refresh_history()

    def action_next_chart(self) -> None:
        self.query_one(ChartPanel).next_chart()

    def action_previous_chart(self) -> None:
        self.query_one(ChartPanel).previous_chart()

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    def action_help(self) -> None:
        self.notify(
            "r — запуск · h — история · F5 — обновить · Ctrl+L — очистить лог · q — выход",
            title="Клавиши",
            timeout=8,
        )

    # ------------------------------------------------------------------
    # run lifecycle

    @work(thread=True, exclusive=True, group="run")
    def _start_run_worker(self, sample: dict[str, Any], params: dict[str, Any]) -> None:
        try:
            run = self.service.start(
                experiment=str(self.current_experiment["id"]),
                token=self.token or "",
                params=params,
                sample=sample,
            )
        except Exception as exc:  # noqa: BLE001 — show the backend error in the UI
            self.call_from_thread(self._run_start_failed, str(exc))
            return
        self.call_from_thread(self._run_started, run.id)

    def _run_started(self, run_id: str) -> None:
        self._run_id = run_id
        self._set_status("queued")
        self.write_log(f"Прогон #{run_id[:8]} создан.")
        if self._poll_timer is not None:
            self._poll_timer.stop()
        self._poll_timer = self.set_interval(0.3, self._poll_run)

    def _run_start_failed(self, error: str) -> None:
        self._busy = False
        self._started_at = None
        self._set_status("error")
        self.notify(error, severity="error", timeout=10)
        self.write_log(f"Ошибка запуска: {error}")

    def _poll_run(self) -> None:
        if self._run_id is None:
            return
        run = self.service.get(self._run_id)
        if run is None:
            return
        self._set_status(run.status)
        if run.status not in TERMINAL_STATUSES:
            return
        if self._poll_timer is not None:
            self._poll_timer.stop()
        self._run_id = None
        self._busy = False
        self._started_at = None
        self.current_run = run
        self._show_run(run)
        self._refresh_history()
        if run.status == ERROR:
            self.notify("Прогон завершился с ошибкой. Подробности — в сводке и логе.", severity="error", timeout=10)
            self.write_log(run.error or "Неизвестная ошибка")
        else:
            self.notify(f"Прогон #{run.id[:8]} готов.", timeout=4)

    def _show_run(self, run: Any) -> None:
        summary_body = self.query_one("#summary-body", Static)
        width = summary_body.size.width or 100
        message = run.message
        if run.status == ERROR and run.error:
            first_line = run.error.splitlines()[0]
            message = f"Прогон завершился с ошибкой: {first_line}"
        summary_body.update(render_summary(run.summary, message=message, width=width))
        self.query_one(ChartPanel).set_charts(run.charts)
        self._update_status(run=run)
        tabs = self.query_one(TabbedContent)
        if run.status == ERROR:
            tabs.active = "summary"
        elif run.summary is not None or run.charts:
            tabs.active = "summary"

    # ------------------------------------------------------------------
    # history / form

    def _refresh_history(self) -> None:
        table = self.query_one("#history-table", DataTable)
        table.clear()
        try:
            runs = self.service.list(limit=100)
        except Exception as exc:  # noqa: BLE001 — history failure must not kill the UI
            self.write_log(f"Не удалось прочитать историю: {exc}")
            return
        for run in runs:
            duration = "—"
            if run.started_at is not None:
                finished = run.finished_at or datetime.now(run.started_at.tzinfo)
                seconds = max(0, int((finished - run.started_at).total_seconds()))
                duration = f"{seconds // 60:02d}:{seconds % 60:02d}"
            created = run.created_at.astimezone().strftime("%d.%m %H:%M")
            table.add_row(
                run.id[:8],
                self._experiment_title(run.experiment),
                _STATUS_LABELS.get(run.status, run.status),
                created,
                duration,
                key=run.id,
            )

    async def _open_run(self, run_id: str) -> None:
        run = self.service.get(run_id)
        if run is None:
            self.notify("Прогон не найден.", severity="error")
            return
        experiment = self._experiment_by_id(run.experiment)
        if experiment is None:
            self.notify(f"Неизвестный эксперимент: {run.experiment}", severity="error")
            return
        await self._select_experiment(experiment)
        form = self.query_one(ParameterForm)
        await form.apply_values(sample=run.sample, params=run.params)
        self.current_run = run
        self._show_run(run)
        self.notify(f"Открыт прогон #{run.id[:8]}.")

    async def _select_experiment(self, experiment: dict[str, Any]) -> None:
        self.current_experiment = experiment
        form = self.query_one(ParameterForm)
        await form.set_experiment(experiment)
        options = self.query_one("#experiments", OptionList)
        for index, item in enumerate(self.experiments):
            if item["id"] == experiment["id"]:
                options.highlighted = index
                break
        self.query_one(ChartPanel).set_charts([])
        self.query_one("#summary-body", Static).update("Сводка появится после завершения прогона.")
        self._update_status()

    async def _reset_form(self) -> None:
        form = self.query_one(ParameterForm)
        await form.set_experiment(self.current_experiment)

    # ------------------------------------------------------------------
    # status / log

    def _set_status(self, phase: str | None = None) -> None:
        self._update_status(phase=phase)

    def _update_status(self, *, phase: str | None = None, run: Any = None) -> None:
        mode = "demo" if self.demo else ("embedded" if self.token else "нет токена")
        parts = [f"Режим: {mode}", f"Эксперимент: {self.current_experiment['title']}"]
        if run is not None:
            parts.append(f"Прогон: {_STATUS_LABELS.get(run.status, run.status)}")
            if run.finished_at is not None and run.started_at is not None:
                seconds = int((run.finished_at - run.started_at).total_seconds())
                parts.append(f"{seconds // 60:02d}:{seconds % 60:02d}")
        elif phase is not None:
            parts.append(f"Прогон: {_STATUS_LABELS.get(phase, phase)}")
            if self._started_at is not None:
                seconds = int(time.monotonic() - self._started_at)
                parts.append(f"{seconds // 60:02d}:{seconds % 60:02d}")
        elif self.current_run is not None:
            parts.append(f"Последний: {_STATUS_LABELS.get(self.current_run.status, self.current_run.status)}")
        self.query_one("#status", Static).update("  ·  ".join(parts))

    def write_log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.query_one("#log", RichLog).write(f"{stamp}  {message}")

    # ------------------------------------------------------------------
    # helpers

    def _experiment_by_id(self, experiment_id: str | None) -> dict[str, Any] | None:
        for experiment in self.experiments:
            if experiment["id"] == experiment_id:
                return experiment
        return None

    def _experiment_title(self, experiment_id: str) -> str:
        experiment = self._experiment_by_id(experiment_id)
        return str(experiment["title"]) if experiment is not None else experiment_id
