"""Completion for commands and their arguments.

Completion never executes anything: it returns the replaceable prefix and the
ranked suggestions; the composer rewrites the line. The same suggestions feed
the overlay, so the palette and Tab always agree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from tinvest.runs.models import (
    CANCELED,
    DONE,
    ERROR,
    PREPARING_SAMPLE,
    QUEUED,
    RUNNING,
)
from tinvest.tui.commands.registry import COMMANDS, find_command
from tinvest.tui.theme import theme_choices


@dataclass(frozen=True)
class Suggestion:
    value: str
    label: str = ""
    description: str = ""
    kind: str = "command"
    suffix: str = ""

    def display(self) -> str:
        return self.label or self.value


@dataclass
class CompletionResult:
    start: int
    query: str
    items: list[Suggestion] = field(default_factory=list)


RUN_STATUSES: tuple[str, ...] = (
    QUEUED,
    PREPARING_SAMPLE,
    RUNNING,
    DONE,
    ERROR,
    CANCELED,
)

PORTFOLIO_SUBCOMMANDS: tuple[tuple[str, str], ...] = (
    ("show", "Таблица активного портфеля"),
    ("use", "Переключить чат на другой портфель"),
    ("new", "Создать портфель"),
    ("edit", "Изменить имя и состав"),
    ("rename", "Переименовать активный портфель"),
    ("add", "Добавить тикеры в активный портфель"),
    ("remove", "Убрать тикеры из активного портфеля"),
)

OUTPUT_MODES: tuple[tuple[str, str], ...] = (
    ("data", "Скрыто в TUI (по умолчанию): не сохранять PNG, /charts покажет"),
    ("charts", "Показывать графики в TUI, не сохранять PNG"),
    ("save", "Сохранять PNG в папку и присылать ссылку в чат"),
)


def _match(items: list[Suggestion], query: str) -> list[Suggestion]:
    needle = query.lower()
    if not needle:
        return items
    return [
        item
        for item in items
        if needle in item.value.lower() or needle in item.label.lower()
    ]


def command_suggestions(query: str = "") -> list[Suggestion]:
    items = [
        Suggestion(
            value=f"/{command.name}",
            label=command.display_usage,
            description=command.description,
            kind="command",
            suffix=" ",
        )
        for command in COMMANDS
    ]
    return _match(items, query)


def experiment_suggestions(experiments: list[dict[str, Any]], query: str = "") -> list[Suggestion]:
    items = [
        Suggestion(
            value=str(experiment["id"]),
            label=str(experiment["id"]),
            description=str(experiment.get("description") or experiment.get("title") or ""),
            kind="experiment",
        )
        for experiment in experiments
    ]
    return _match(items, query)


def _parameter_suggestions(experiment_id: str, query: str) -> list[Suggestion]:
    from tinvest.tui.params import parameter_keys, split_key, field_by_name, sample_field_by_name

    items: list[Suggestion] = []
    for key in parameter_keys(experiment_id):
        resolved = split_key(key, experiment_id)
        spec = None
        if resolved is not None:
            section, name = resolved
            spec = sample_field_by_name(name) if section == "sample" else field_by_name(experiment_id, name)
        description = ""
        if spec is not None:
            description = str(spec.get("label") or "")
            default = spec.get("default")
            if default is not None:
                description = f"{description}, по умолчанию {default}".strip(", ")
        items.append(Suggestion(value=key, label=key, description=description, kind="param"))
    return _match(items, query)


def _run_suggestions(runs: list[Any], query: str) -> list[Suggestion]:
    items: list[Suggestion] = []
    for run in runs:
        title = getattr(run, "experiment", "")
        status = getattr(run, "status", "")
        mode = getattr(run, "mode", "")
        created = getattr(run, "created_at", None)
        stamp = created.strftime("%d.%m %H:%M") if created is not None else ""
        items.append(
            Suggestion(
                value=str(run.id)[:8],
                label=str(run.id)[:8],
                description=f"{title} · {status} · {mode} · {stamp}",
                kind="run",
            )
        )
    return _match(items, query)


def _portfolio_suggestions(portfolios: list[Any], query: str) -> list[Suggestion]:
    items: list[Suggestion] = []
    for portfolio in portfolios:
        name = str(getattr(portfolio, "name", "") or "")
        if not name:
            continue
        count = len(getattr(portfolio, "tickers", ()) or ())
        description = f"{count} тикеров"
        if getattr(portfolio, "is_default", False):
            description += " · защищён"
        items.append(Suggestion(value=name, label=name, description=description, kind="portfolio"))
    return _match(items, query)


def ticker_suggestions(tickers: list[str] | tuple[str, ...], query: str) -> list[Suggestion]:
    items = [
        Suggestion(value=ticker, label=ticker, description="Тикер", kind="ticker")
        for ticker in tickers
    ]
    return _match(items, query)


def complete_line(
    line: str,
    *,
    experiments: list[dict[str, Any]],
    experiment_id: str = "distribution",
    runs: list[Any] | None = None,
    charts: list[dict[str, Any]] | None = None,
    themes: tuple[str, ...] | None = None,
    portfolios: list[Any] | None = None,
    portfolio_tickers: list[str] | tuple[str, ...] | None = None,
) -> CompletionResult | None:
    """Return the completion for the cursor-at-end command line.

    ``None`` means "this line is not a command" (a note, no completion).
    """
    if not line.startswith("/"):
        return None
    start = line.rfind(" ") + 1
    query = line[start:]
    before = line[:start].strip()

    if start == 0:
        return CompletionResult(start=0, query=query, items=command_suggestions(query))

    tokens = before.split()
    if not tokens:
        return CompletionResult(start=start, query=query, items=command_suggestions(query))
    command = find_command(tokens[0])
    if command is None:
        return CompletionResult(start=start, query=query, items=command_suggestions(query))

    tail = tokens[1:]
    name = command.name

    if name == "experiment":
        return CompletionResult(
            start, query, experiment_suggestions(experiments, query)
        )
    if name in {"run", "demo"}:
        return CompletionResult(
            start, query, experiment_suggestions(experiments, query)
        )
    if name in {"open", "clone", "summary"}:
        return CompletionResult(start, query, _run_suggestions(runs or [], query))
    if name == "charts":
        chart_titles = ", ".join(str(chart.get("title") or chart.get("id")) for chart in charts or [])
        items = _run_suggestions(runs or [], query)
        if chart_titles:
            items = [
                Suggestion(
                    value=item.value,
                    label=item.label,
                    description=f"{item.description} · графики: {chart_titles}",
                    kind=item.kind,
                )
                for item in items
            ]
        return CompletionResult(start, query, items)
    if name == "history":
        if query.startswith("--"):
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(value="--experiment", label="--experiment", description="Фильтр по эксперименту", kind="flag", suffix=" "),
                        Suggestion(value="--status", label="--status", description="Фильтр по статусу", kind="flag", suffix=" "),
                        Suggestion(value="--mode", label="--mode", description="Фильтр live/demo", kind="flag", suffix=" "),
                    ],
                    query,
                ),
            )
        if tail and tail[-1] == "--experiment":
            return CompletionResult(start, query, experiment_suggestions(experiments, query))
        if tail and tail[-1] == "--status":
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(value=status, label=status, description="Статус прогона", kind="status")
                        for status in RUN_STATUSES
                    ],
                    query,
                ),
            )
        if tail and tail[-1] == "--mode":
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(value="live", label="live", description="Реальный прогон", kind="mode"),
                        Suggestion(value="demo", label="demo", description="Синтетические данные", kind="mode"),
                    ],
                    query,
                ),
            )
        return CompletionResult(start, query, [])
    if name == "portfolios":
        return CompletionResult(start, query, [])
    if name == "portfolio":
        if not tail:
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(
                            value=subcommand,
                            label=subcommand,
                            description=description,
                            kind="subcommand",
                            suffix=" ",
                        )
                        for subcommand, description in PORTFOLIO_SUBCOMMANDS
                    ],
                    query,
                ),
            )
        subcommand = tail[0].lower()
        if subcommand in {"use", "edit", "rename"}:
            return CompletionResult(
                start, query, _portfolio_suggestions(portfolios or [], query)
            )
        if subcommand in {"add", "remove"}:
            return CompletionResult(
                start, query, ticker_suggestions(portfolio_tickers or [], query)
            )
        if subcommand == "new" and len(tail) >= 2:
            return CompletionResult(
                start, query, ticker_suggestions(portfolio_tickers or [], query)
            )
        return CompletionResult(start, query, [])
    if name in {"params", "set"}:
        if name == "params" and not tail:
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(value="show", label="show", description="Таблица параметров в ленту", kind="subcommand"),
                        Suggestion(value="reset", label="reset", description="Сбросить к значениям каталога", kind="subcommand"),
                        Suggestion(value="set", label="set", description="Установить один параметр", kind="subcommand", suffix=" "),
                    ],
                    query,
                ),
            )
        if name == "set" or (tail and tail[0] == "set"):
            return CompletionResult(start, query, _parameter_suggestions(experiment_id, query))
        return CompletionResult(start, query, [])
    if name == "theme":
        choices = themes or theme_choices()
        return CompletionResult(
            start,
            query,
            _match(
                [
                    Suggestion(value=theme, label=theme, description="Тема Textual", kind="theme")
                    for theme in ("status",) + tuple(choices)
                ],
                query,
            ),
        )
    if name == "settings":
        if not tail:
            return CompletionResult(
                start,
                query,
                _match(
                    [
                        Suggestion(value="output", label="output", description="Режим вывода", kind="subcommand", suffix=" "),
                        Suggestion(value="theme", label="theme", description="Тема", kind="subcommand", suffix=" "),
                    ],
                    query,
                ),
            )
        if tail[0] == "output":
            return CompletionResult(
                start,
                query,
                [
                    Suggestion(value=mode, label=mode, description=description, kind="mode")
                    for mode, description in OUTPUT_MODES
                    if not query or query.lower() in mode
                ],
            )
        if tail[0] == "theme":
            choices = themes or theme_choices()
            return CompletionResult(
                start,
                query,
                [
                    Suggestion(value=theme, label=theme, description="Тема Textual", kind="theme")
                    for theme in choices
                    if not query or query.lower() in theme.lower()
                ],
            )
        return CompletionResult(start, query, [])
    if name == "log":
        return CompletionResult(
            start,
            query,
            _match(
                [Suggestion(value="clear", label="clear", description="Очистить лог", kind="subcommand")],
                query,
            ),
        )
    return CompletionResult(start, query, [])


def apply_completion(line: str, suggestion: Suggestion, start: int) -> str:
    """Replace the current token with ``suggestion`` keeping the rest intact."""
    prefix = line[:start]
    return prefix + suggestion.value + suggestion.suffix
