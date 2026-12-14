"""One command registry: palette, completion, help and execution.

The registry has no Textual import: tests can parse and describe commands
without a terminal. Handlers live on ``CommandHost`` (the App); a command only
names its handler method.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import shlex


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    usage: str = ""
    aliases: tuple[str, ...] = ()
    subcommands: tuple[str, ...] = ()
    category: str = "system"
    handler: str = ""
    destructive: bool = False

    @property
    def display_usage(self) -> str:
        return self.usage or f"/{self.name}"

    def matches(self, name: str) -> bool:
        return name == f"/{self.name}" or name in {f"/{alias}" for alias in self.aliases}


COMMANDS: tuple[Command, ...] = (
    # chats
    Command(
        "new",
        "Новый чат и переключиться на него",
        "/new [name]",
        category="chat",
        handler="cmd_new",
    ),
    Command(
        "chats",
        "Список чатов: переключение, создание, переименование",
        "/chats",
        category="chat",
        handler="cmd_chats",
    ),
    Command(
        "rename",
        "Переименовать текущий чат",
        "/rename <name>",
        category="chat",
        handler="cmd_rename",
    ),
    # portfolios
    Command(
        "portfolios",
        "Портфели: переключение, создание, имя, состав, удаление",
        "/portfolios",
        category="portfolio",
        handler="cmd_portfolios",
    ),
    Command(
        "portfolio",
        "Активный портфель: показ, переключение, правка состава",
        "/portfolio [show|use|new|edit|rename|add|remove] …",
        subcommands=("show", "use", "new", "edit", "rename", "add", "remove"),
        category="portfolio",
        handler="cmd_portfolio",
    ),
    # experiment selection
    Command(
        "experiment",
        "Выбрать эксперимент из пикера с описаниями",
        "/experiment [id]",
        category="experiment",
        handler="cmd_experiment",
    ),
    Command(
        "distribution",
        "Распределение доходностей: волатильность и нормальность",
        "/distribution",
        category="experiment",
        handler="cmd_experiment_shortcut",
    ),
    Command(
        "volume",
        "Влияние объёма: аномальный оборот против будущей волатильности",
        "/volume",
        category="experiment",
        handler="cmd_experiment_shortcut",
    ),
    Command(
        "correlation",
        "Корреляции: попарные связи и режимы рыночной волатильности",
        "/correlation",
        category="experiment",
        handler="cmd_experiment_shortcut",
    ),
    Command(
        "hypotheses",
        "Гипотезы: автокорреляция, ARCH, день недели, устойчивость",
        "/hypotheses",
        category="experiment",
        handler="cmd_experiment_shortcut",
    ),
    Command(
        "vol_forecast",
        "Прогноз повышенной реализованной волатильности",
        "/vol_forecast",
        category="experiment",
        handler="cmd_experiment_shortcut",
    ),
    Command(
        "params",
        "Параметры эксперимента: форма, показ, сброс, установка",
        "/params [show|reset|set <key> <value>]",
        subcommands=("show", "reset", "set"),
        category="experiment",
        handler="cmd_params",
    ),
    Command(
        "set",
        "Установить параметр: /set horizon 10",
        "/set <key> <value>",
        category="experiment",
        handler="cmd_set",
    ),
    # runs
    Command(
        "run",
        "Запустить текущий или указанный эксперимент (live)",
        "/run [experiment]",
        category="runs",
        handler="cmd_run",
    ),
    Command(
        "demo",
        "Запустить на синтетических данных, без токена",
        "/demo [experiment]",
        category="runs",
        handler="cmd_demo",
    ),
    Command(
        "stop",
        "Отменить прогон текущего чата или указанный (включая очередь)",
        "/stop [id]",
        aliases=("cancel",),
        category="runs",
        handler="cmd_stop",
        destructive=True,
    ),
    Command(
        "history",
        "История прогонов; Enter — вставить в ленту",
        "/history [--experiment ID] [--status STATUS] [--mode live|demo]",
        category="runs",
        handler="cmd_history",
    ),
    Command(
        "open",
        "Вставить сохранённый прогон в ленту",
        "/open <id>",
        category="runs",
        handler="cmd_open",
    ),
    Command(
        "clone",
        "Загрузить выборку и параметры прогона в текущий чат",
        "/clone <id>",
        category="runs",
        handler="cmd_clone",
    ),
    Command(
        "copy",
        "Скопировать результаты последнего прогона: метрика — значение",
        "/copy",
        category="runs",
        handler="cmd_copy",
    ),
    # view
    Command(
        "summary",
        "Повторно вставить сводку последнего/указанного прогона",
        "/summary [id]",
        category="view",
        handler="cmd_summary",
    ),
    Command(
        "charts",
        "Вставить графики последнего/указанного прогона",
        "/charts [id]",
        category="view",
        handler="cmd_charts",
    ),
    Command(
        "search",
        "Поиск по чату и истории команд (Ctrl+R)",
        "/search [query]",
        category="view",
        handler="cmd_search",
    ),
    Command(
        "theme",
        "Тема: status, экран настроек или имя",
        "/theme [name|status]",
        category="view",
        handler="cmd_theme",
    ),
    Command(
        "settings",
        "Строчный экран настроек с автосохранением",
        "/settings [output data|charts|save|theme <name>]",
        category="view",
        handler="cmd_settings",
    ),
    Command(
        "status",
        "Карточка состояния в ленту",
        "/status",
        category="view",
        handler="cmd_status",
    ),
    Command(
        "log",
        "Лог сессии; /log clear — очистить",
        "/log [clear]",
        category="view",
        handler="cmd_log",
    ),
    Command(
        "doctor",
        "Проверка окружения (токен, каталоги, Textual)",
        "/doctor",
        category="view",
        handler="cmd_doctor",
    ),
    # system
    Command(
        "help",
        "Справка по командам и клавишам",
        "/help",
        category="system",
        handler="cmd_help",
    ),
    Command(
        "quit",
        "Выход",
        "/quit",
        aliases=("exit", "q"),
        category="system",
        handler="cmd_quit",
        destructive=True,
    ),
)

#: Experiment ids exposed as direct commands.
EXPERIMENT_COMMANDS: tuple[str, ...] = (
    "distribution",
    "volume",
    "correlation",
    "hypotheses",
    "vol_forecast",
)


@dataclass(frozen=True)
class ParsedCommand:
    name: str
    args: list[str] = field(default_factory=list)
    flags: dict[str, str | bool] = field(default_factory=dict)
    raw: str = ""
    command: Command | None = None


class CommandSyntaxError(ValueError):
    """Raised for an unbalanced quote or a flag without a value."""


def find_command(name: str) -> Command | None:
    """Resolve ``/run``, ``/q`` or ``run`` to a command."""
    cleaned = name.strip()
    if not cleaned:
        return None
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    for command in COMMANDS:
        if command.matches(cleaned):
            return command
    return None


def suggest_command(name: str) -> str | None:
    names: list[str] = []
    for command in COMMANDS:
        names.append(f"/{command.name}")
        names.extend(f"/{alias}" for alias in command.aliases)
    matches = difflib.get_close_matches(name.strip(), names, n=1, cutoff=0.5)
    return matches[0] if matches else None


def parse_command(line: str) -> ParsedCommand:
    """Split a command line into name, positional args and ``--flag`` values."""
    raw = line.strip()
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:  # unbalanced quotes
        raise CommandSyntaxError(str(exc)) from exc
    if not tokens:
        raise CommandSyntaxError("пустая команда")
    name = tokens[0]
    args: list[str] = []
    flags: dict[str, str | bool] = {}
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("--") and len(token) > 2:
            body = token[2:]
            if "=" in body:
                key, value = body.split("=", 1)
                flags[key] = value
            elif index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
                flags[body] = tokens[index + 1]
                index += 1
            else:
                flags[body] = True
        else:
            args.append(token)
        index += 1
    command = find_command(name)
    return ParsedCommand(
        name=name.lstrip("/"),
        args=args,
        flags=flags,
        raw=raw,
        command=command,
    )


def help_groups() -> list[tuple[str, list[Command]]]:
    """Commands grouped for help and the palette."""
    order = ("experiment", "runs", "chat", "portfolio", "view", "system")
    labels = {
        "experiment": "Эксперименты",
        "runs": "Прогоны",
        "chat": "Чаты",
        "portfolio": "Портфели",
        "view": "Вид",
        "system": "Система",
    }
    groups: list[tuple[str, list[Command]]] = []
    for category in order:
        members = [command for command in COMMANDS if command.category == category]
        if members:
            groups.append((labels.get(category, category), members))
    return groups
