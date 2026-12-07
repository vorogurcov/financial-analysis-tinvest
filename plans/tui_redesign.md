# Tinvest TUI v2: транскрипт, чаты, отмена и режимы вывода

**Ревизия 2.** Учитывает уточнения: транскрипт вместо Workbench, чаты с именами, эксперименты через команды, `Ctrl+R` — поиск, отмена прогона, `/demo` в сессии, удаление старого интерфейса, два режима вывода, прокрутка мышью.

**Статус:** реализовано (фазы 0–6); фактические отклонения и проверка — в §19.
**База:** код `src/backend/tinvest`, `dsh-TUI` (`b4dfb575`), Планы 1 и 2 из предыдущего обсуждения.

---

## 0. Что изменилось после уточнений

| Решение | Было в ревизии 1 | Стало |
|---|---|---|
| Главный экран | Workbench с формой | **Транскрипт + composer** |
| Результаты | Отдельный Run Viewer | **Inline в ленте чата** |
| Эксперименты | Список слева + форма | **Выбор командой; описание — в строке подсказки/палитры** |
| Лента | Одна на приложение | **Чаты: `/new`, имя, переключение, сохранение** |
| `Ctrl+R` | Запуск | **Поиск** |
| Отмена | Нет | **Кооперативная отмена: `/stop`, `Ctrl+C`** |
| Demo | Только `--demo` | **`--demo` + `/demo` в текущей сессии** |
| Старый UI | `--classic` на переходный период | **Удаляем полностью** |
| Мышь | Отключена | **Колесо мыши листает ленту** |
| Темы | `dark`/`light`/ANSI | Без изменений, нативный Textual `Theme` |
| Режимы вывода | Не было | **`data` / `charts`, настройка в `/settings`** |

---

## 1. Короткий вердикт

Строим **терминальный исследовательский чат**: одна лента, один composer, эксперименты и действия — slash-командами, результаты — карточками, таблицами и (опционально) графиками прямо в ленте. Чаты — это именованные исследовательские сессии; каждая хранит свою ленту и контекст (эксперимент, параметры).

Ключевые решения:

- **Textual остаётся**, но UI переписывается с нуля; старый `app.py` и вкладочный Workbench удаляются.
- **Домен расширяется** там, где иначе UI врал бы: кооперативная отмена, `mode` прогона, статус `canceled`, метаданные вывода экспериментов, `FieldSpec` для `compare`/`ticker`.
- **Мышь включена** для колеса; клики не обязательны.
- **Два режима вывода — это режим представления, а не фильтр возможностей.** Подробный фидбек — в §11.

---

## 2. Что подтверждено кодом (и что из этого следует)

| Факт | Где | Следствие |
|---|---|---|
| У `RunService` нет отмены | `runs/service.py`: `start()` запускает `threading.Thread`, не хранит событие отмены | Добавляем `CancelToken`, `cancel(run_id)`, статус `canceled` |
| Runner не проверяет отмену | `execution/runner.py`: только `on_phase` | Добавляем `cancel` в сигнатуру и checkpoints в analytics |
| Один runner на сервис | `tui/cli.py:26–38` | Меняем на `runners: Mapping[str, RunnerFn]`, `start(mode=...)` |
| `Run` не хранит `mode` и лог | `runs/models.py:78–101` | Добавляем `mode`; исторический лог не обещаем |
| В `Run` нет полных таблиц | `run_experiment` возвращает только `summary` и `charts`; типизированные таблицы анализа (`DistributionTables`, `VolumeTables`, ...) остаются внутри и не сохраняются | Data-режим показывает summary/коэффициенты, но не per-ticker/pair таблицы |
| `FieldSpec` неполон | `catalog.py`; `compare`/`ticker` — спецкейс в `tui/widgets/form.py` и web | Чиним каталог отдельным коммитом |
| `step` не валидируется | `parse_field()` в `form.py:15–47` | Реализуем или явно фиксируем, что это UI-подсказка |
| Textual 8.2.8 умеет `Theme.variables` и горячую смену | прототип | Не пишем свой `build_css` |
| Кастомная `Theme(ansi=True)` в 8.2.8 падает | прототип | Используем встроенные `ansi-dark`/`ansi-light` |
| `App.run(mouse=True)` по умолчанию | `textual.app.App.run` | Колесо работает; не отключаем mouse |
| `ENABLE_COMMAND_PALETTE = True` сейчас | `tui/app.py:65` | Выключаем, чтобы не было второй командной системы |
| База тестов зелёная | 32 passed (`test_tui_app.py` + `test_tui_render.py`) | `test_tui_render.py`/`test_runs_store.py` — регрессия, `test_tui_app.py` переписываем |
| Рабочее дерево dirty | `git status` | Перед работой зафиксировать diff; не делать reset/clean |

---

## 3. Целевая модель

### 3.1. Экран

```text
╭─ TINVEST · research-1 ────────────────────────────── DEMO · data ─╮
│                                                                    │
│  ❯ /experiment volume                                              │
│  ℹ Влияние объёма: аномальный оборот против модуля доходности      │
│    и будущей волатильности.                                        │
│    Параметры: horizon=5, volume_window=21, min_rows=100            │
│                                                                    │
│  ❯ /run                                                            │
│  ╭─ RUN #17936a84 · volume · DEMO ───────────────────── ✓ done ─╮  │
│  │ Тикеров: 80 · коэффициент B: 0.041 (p=0.003) · 00:18        │  │
│  ╰──────────────────────────────────────────────────────────────╯  │
│  ┌─ СВОДКА ─────────────────────────────────────────────────────┐  │
│  │ Показатель                         Значение                    │  │
│  │ Тикеров                            80                          │  │
│  │ coef_a                             0.012                       │  │
│  │ p_value_a                          0.041                       │  │
│  │ ...                                                           │  │
│  └───────────────────────────────────────────────────────────────┘  │
│                                                                    │
│  ❯ /run correlation                                                │
│  ╭─ RUN #27a8b114 · correlation · DEMO ──────────────── ⠋ running ─╮│
│  │ подготовка выборки ✓ · расчёт ⠋ · 00:07                        ││
│  ╰─────────────────────────────────────────────────────────────────╯│
│                                                                    │
│                                                                    │
├────────────────────────────────────────────────────────────────────┤
│ ❯ /run█                                                            │
│ ↑↓ история · Tab дополнить · Enter выполнить · Esc закрыть         │
│ research-1 · volume · ⠋ running 00:07 · data · dark                │
╰────────────────────────────────────────────────────────────────────╯
```

- **Transcript** — вертикально скроллируемая лента; колесо мыши листает её.
- **Composer** — одна строка ввода; `/` открывает палитру, `Enter` выполняет.
- **Suggestion overlay** — над composer, до 5 строк; слева команда/эксперимент, справа — описание.
- **Status line** — чат, текущий эксперимент, активный прогон/фаза, режим вывода, тема.
- **Modals** — параметры, настройки, история, чаты, help, log, поиск, подтверждения.

Никакого Workbench, боковой колонки экспериментов, вкладок и отдельного Run Viewer.

### 3.2. Чаты

Чат — именованная исследовательская сессия. В одном чате можно последовательно запускать сколько угодно экспериментов; лента и контекст сохраняются.

```python
@dataclass(frozen=True)
class ChatEntry:
    kind: str                 # command | note | info | warn | error | experiment | run
    ts: str                   # ISO
    text: str | None = None
    run_id: str | None = None
    mode: str | None = None   # live | demo

@dataclass
class Chat:
    id: str
    name: str
    created_at: datetime
    updated_at: datetime
    experiment_id: str
    sample: dict[str, Any]
    params: dict[str, Any]
    entries: list[ChatEntry]
    command_history: list[str]
```

- Файлы: `data/state/chats/<uuid>.json` (рядом с `runs`, чтобы ссылки на прогоны жили вместе).
- `--runs-dir` сдвигает `state_dir`: чаты и настройки лежат в `runs_dir.parent`.
- `ChatStore`: `list()`, `load(id)`, `save(chat)`, `delete(id)`, `last()`.
- `settings` (`data/state/tui.json`): `theme`, `output_mode`, `last_chat_id`.
- При старте открывается последний чат; если его нет — создаётся `main`.
- `/new [name]` — создать и переключиться; без имени — `chat-<N>`.
- `/chats` — модальный список; `Enter` переключить, `n` новый, `r` переименовать, `d` удалить (с подтверждением).
- `/rename <name>` — переименовать текущий.
- Пока идёт активный прогон, `/new` и переключение чата через `/chats` блокируются: иначе непонятно, в какую ленту попадёт результат. Сначала `/stop` или дождаться завершения.
- Контекст чата (эксперимент, sample, params) восстанавливается при переключении.
- Лента сохраняется после каждой команды/результата (атомарная запись; debounce 0.2 с).
- `run`-запись хранит только `run_id`; при загрузке результат берётся из `RunService.get`. Если прогон удалён — placeholder «прогон не найден».
- Активный прогон при перезапуске: запись остаётся, статус восстанавливается через `recover()`.

### 3.3. Выбор эксперимента через команды

- `/experiment` без аргумента — пикер экспериментов; строки: `id`, название и **описание справа** (тот же компонент, что палитра команд).
- `/experiment <id>` — выбрать сразу.
- **Прямые команды экспериментов** — `/distribution`, `/volume`, `/correlation`, `/hypotheses`, `/vol_forecast`: выбрать эксперимент; в палитре у каждой команды справа видно её описание. Это и есть «эксперименты через команды с комментарием сбоку».
- `/run <id>` — выбрать и запустить.
- `/params` — модальная форма параметров текущего эксперимента; `/set <key> <value>` — быстрый set; `/params show` — таблица в ленту; `/params reset`.
- При выборе эксперимента в ленту добавляется карточка: название, полное описание, текущие параметры, подсказка `/params` / `/run`.

Прямые команды экспериментов **только выбирают** эксперимент, но не запускают его: запуск всегда `/run` (или `/demo`). Так выбор и исполнение не смешиваются.

Это закрывает требование «у команд есть комментарии сбоку»: и палитра команд, и пикер экспериментов используют один `SuggestionList` с колонкой описания.

### 3.4. Composer и мышь

- Composer — `Input` с историей команд, палитрой и completion.
- Строка без `/` — **заметка** в ленту (не команда, не выполнение). Это позволяет вести исследовательский журнал.
- Строка с `/` — команда; неизвестная команда — ошибка, без побочных эффектов.
- Мышь:
  - `App.run(mouse=True)` (по умолчанию) — колесо листает `Transcript` и модальные списки.
  - Клики не обязательны; никакое действие не зависит от мыши.
  - Текстовое выделение в терминале может требовать `Shift`; это приемлемо.
  - `Transcript` — `VerticalScroll`; дочерние записи `can_focus=False`, чтобы колесо всплывало к контейнеру.
- Автоскролл: если пользователь внизу — новые записи прокручивают вниз; если он поднялся — не дёргаем (показываем индикатор «новые»).

---

## 4. Команды

### 4.1. Реестр

```python
@dataclass(frozen=True)
class Command:
    name: str
    description: str
    usage: str = ""
    aliases: tuple[str, ...] = ()
    subcommands: tuple[str, ...] = ()
    category: str = "system"      # chat / runs / experiment / view / system
    completer: Completer | None = None
    handler: str = ""             # метод CommandHost
    destructive: bool = False
```

Один реестр питает палитру, `/help`, completion, исполнение и проверку опечаток.

Палитра: максимум 5 видимых строк; слева — имя и `usage`, справа — `description`; `↑/↓`, `Tab`, `Enter`, `Esc`, `PgUp/PgDn`, `1..9`.

### 4.2. Каталог v1

| Команда | Аргументы | Действие |
|---|---|---|
| `/new` | `[name]` | Новый чат; имя обязательно, если задано |
| `/chats` | — | Список чатов; переключение/создание/переименование |
| `/rename` | `<name>` | Переименовать текущий чат |
| `/experiment` | `[id]` | Пикер с описаниями или прямой выбор |
| `/distribution`, `/volume`, `/correlation`, `/hypotheses`, `/vol_forecast` | — | Выбрать эксперимент; описание — в палитре справа |
| `/params` | `show`, `reset`, `set <key> <value>` | Форма/таблица/сброс/установка |
| `/set` | `<key> <value>` | Алиас `/params set` |
| `/run` | `[experiment]` | Запуск текущего/указанного эксперимента |
| `/demo` | `[experiment]` | Запуск в demo-режиме в текущей сессии |
| `/stop` | — | Отменить активный прогон; алиас `/cancel` |
| `/history` | `[--experiment ID] [--status STATUS]` | История прогонов; `Enter` — вставить результат в ленту |
| `/open` | `<id>` | Вставить сохранённый прогон в ленту |
| `/clone` | `<id>` | Загрузить sample/params прогона в текущий чат |
| `/summary` | — | Повторно вставить сводку последнего прогона |
| `/charts` | `[id]` | Вставить графики последнего/указанного прогона (в `data`-режиме — по явному запросу, только на сессию) |
| `/settings` | `[output data\|charts]` | Настройки: режим вывода, тема |
| `/theme` | `[name\|status]` | Пикер/смена/статус темы |
| `/search` | `[query]` | Поиск по чату (то же, что `Ctrl+R`) |
| `/log` | `[clear]` | Лог сессии |
| `/status` | — | Карточка состояния в ленту |
| `/doctor` | — | Проверка окружения |
| `/help` | — | Справка |
| `/quit` | — | Выход (алиасы `/exit`, `/q`) |

Не входят в v1: `/compare`, `/preset`, `/export`, `/config`, Workbench, Run Viewer.

### 4.3. Completion

- `/experiment <Tab>` и `/run <Tab>` → эксперименты с описаниями.
- `/params set <Tab>` → `sample.*` и `<experiment>.*`.
- `/theme <Tab>` → темы.
- `/open`/`/clone <Tab>` → короткие id прогонов.
- `/charts <Tab>` → id/заголовки графиков.
- `/history --status <Tab>` → статусы.
- `/settings output <Tab>` → `data`, `charts`.

Дополнение не выполняет команду; оно меняет строку ввода.

### 4.4. Ошибки

```text
✗ Неизвестная команда: /ran
Возможно, вы имели в виду /run.
Введите /help.
```

Никакой отправки «модели», никакого неявного запуска. Строка без `/` — заметка, а не команда.

---

## 5. Клавиатура

| Клавиша | Контекст | Действие |
|---|---|---|
| `Enter` | composer | Выполнить команду / добавить заметку / подтвердить палитру |
| `Tab` | composer | Дополнить команду/аргумент |
| `↑`/`↓` | composer | Палитра; при закрытой палитре и пустом вводе — история команд |
| `Esc` | везде | Лестница §5.1 |
| `Ctrl+R` | везде | **Поиск** по текущему чату и истории команд |
| `Ctrl+C` | везде | Если идёт прогон — отменить; иначе очистить ввод; на пустом — двойное нажатие = выход |
| `Ctrl+Q` | везде | Выход; при активном прогоне — подтверждение |
| `Ctrl+L` | везде | Перерисовать экран (не очищает лог) |
| `Ctrl+O` | везде | Открыть/закрыть лог |
| `PgUp`/`PgDn` | transcript/модалки | Постраничная прокрутка |
| `F1` / `?` | везде | Help (`?` — когда composer пуст) |
| `n`/`N` | поиск | Следующее/предыдущее совпадение |
| `1..9` | палитра/пикеры | Быстрый выбор |
| мышь: колесо | transcript/модалки | Прокрутка |

### 5.1. Лестница `Esc`

1. Закрыть модалку/пикер.
2. Закрыть палитру, сохранив черновик.
3. Очистить composer.
4. Ничего (в транскрипте нет экранов, которые нужно «закрывать»).

`Esc` **не отменяет** прогон; для этого `Ctrl+C` или `/stop`.

### 5.2. Лестница `Ctrl+C`

1. Если есть активный прогон — запросить отмену (`/stop`), показать «останавливаю…».
2. Иначе если composer не пуст — очистить.
3. Иначе первое нажатие «взводит» выход, второе в течение 2 секунд — выход.
4. Если отмена уже запрошена, но прогон ещё идёт — не выходить; предложить `Ctrl+Q` с подтверждением.

`Ctrl+Q` при активном прогоне — подтверждение: «Выйти? Прогон будет помечен прерванным при следующем запуске».

---

## 6. Транскрипт

### 6.1. Записи

| Тип | Что содержит | Как рендерится |
|---|---|---|
| `command` | введённая строка | `❯ /run volume`; акцентный цвет |
| `note` | свободный текст | обычный текст, приглушённый |
| `info/warn/error` | сообщение | иконка + текст; цвет из темы |
| `experiment` | id, title, description, params | карточка с описанием и параметрами |
| `run` | run_id, mode | `RunCard`: фазы, время, статус; ниже — summary и (в charts-режиме) графики |
| `search`/`status`/`doctor` | Rich-таблица | таблица в ленте |

`RunCard` обновляется при polling: `queued → preparing_sample → running → done/error/canceled`. На терминальном статусе карточка фиксируется, ниже добавляются summary/графики.

### 6.2. Рендеринг результатов

- Summary: `render_summary(run.summary, message=run.message, width=transcript_width)`.
- Графики: `render_chart(chart, width=..., height=..., color=..., unicode=...)`; по одному блоку на график.
- В `data`-режиме графики не добавляются автоматически; `/charts` может добавить их явно — сессионно, до смены режима или перезапуска.
- В `charts`-режиме после summary добавляются все графики прогона.
- Высота графика — ограниченная (например, 16–22 строки), чтобы лента не превращалась в один график; полный просмотр — `/charts <id>` (тот же рендер, больше высоты).
- На resize графики перерисовываются под новую ширину.
- Ошибки рендера ловятся: в ленту пишется `⚠ не удалось отрисовать график`, остальное приложение живёт.

### 6.3. Поиск (`Ctrl+R`)

- Модалка: `Input` + список совпадений.
- Ищет по тексту записей текущего чата: команды, заметки, сообщения, названия экспериментов, текстовые значения summary; историю команд.
- Результат: тип записи + сниппет; `Enter` прокручивает транскрипт к записи и подсвечивает её; `n/N` — следующее/предыдущее.
- Поиск по всем чатам — v2.1.
- Если искать нечего — «ничего не найдено».

### 6.4. Производительность

- Лента не перерисовывается целиком на каждый polling-тик: обновляется только активный `RunCard`.
- История не перечитывается каждые 300 мс.
- Графики рендерятся один раз при завершении/открытии; на resize — по необходимости.
- Буфер лога ограничен (2000 строк).
- При очень длинном чате — виртуализация не в v1; ограничиваемся ленивой загрузкой последних N записей? Нет: чат небольшой, грузим все; при необходимости позже.

---

## 7. Жизненный цикл прогона и отмена

### 7.1. `RunService`

```python
class RunService:
    def __init__(
        self,
        store: RunStore,
        runners: RunnerFn | Mapping[str, RunnerFn],
        *,
        mode: str = "live",
        ...
    ): ...

    def start(
        self,
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        mode: str | None = None,
    ) -> Run: ...

    def cancel(self, run_id: str) -> bool: ...
```

- `runners` — либо один runner (совместимость с API), либо `{"live": ..., "demo": ...}`.
- Сохраняем старый параметр `runner=` (его использует `api/runs.py` и тесты); `runners=` — новый. `mode` по умолчанию `"live"`.
- `start(mode=...)` выбирает runner; `Run.mode` сохраняется.
- `cancel(run_id)` ставит `CancelToken`; возвращает `False`, если прогон не активен.
- `_execute` ловит `RunCancelled` и ставит статус `canceled` (без traceback).
- `Run.mode`: `"live" | "demo"`; default `"live"` для старых `run.json`.
- `--demo` задаёт default mode; `/demo` передаёт `mode="demo"` на один прогон.

### 7.2. `CancelToken`

```python
# execution/cancel.py
class RunCancelled(Exception):
    """Пользователь отменил прогон."""

@dataclass
class CancelToken:
    _event: threading.Event = field(default_factory=threading.Event)

    def cancel(self) -> None: self._event.set()
    @property
    def cancelled(self) -> bool: return self._event.is_set()
    def check(self) -> None:
        if self._event.is_set():
            raise RunCancelled("Отменено пользователем")
```

- `run_experiment(..., cancel: CancelToken | None = None)`.
- `demo_run_experiment(..., cancel: CancelToken | None = None)`.
- Через `contextvars`/`threading.local` токен прокидывается в analytics: `analytics/cancel.py` с `check_cancel()`.
- Checkpoints:
  - перед/после сборки выборки (сам сетевой вызов не прерываем);
  - между фазами;
  - per-ticker в `distribution`, `volume`, `correlation`, `hypotheses`, `vol_forecast`;
  - per-window в rolling correlation;
  - каждые N пар в корреляционной матрице;
  - перед/после построения каждого графика.
- Отмена **кооперативная**: длинный вызов numpy/scipy/HTTP не прерывается мгновенно; UI пишет «останавливаю после текущего шага». Это честно и безопасно.
- `RunService.cancel` не убивает поток; поток сам завершает работу на ближайшем checkpoint.
- Статус `canceled` добавляется в `TERMINAL_STATUSES`; `ACTIVE_STATUSES` не меняется.
- API/web: добавить label/тип `canceled`; `ExperimentPage` останавливает polling на `done|error|canceled`.
- Тест: fake runner с циклом `while ...: token.check()`; `service.cancel(id)` → статус `canceled`, `finished_at` заполнен, traceback отсутствует.

### 7.3. Polling

- 300 мс, только при активном прогоне.
- На каждом тике: `service.get(active_id)`, обновление `RunCard` и status line.
- На терминальном статусе: остановить таймер, сохранить запись в чат, добавить summary/графики, обновить историю.
- Ошибки чтения — event line + лог, не падать.

### 7.4. Demo в сессии

- `/demo [experiment]` использует `runners["demo"]`; токен не нужен.
- `/run` использует `runners["live"]`; без токена — понятная ошибка с предложением `/demo`.
- `--demo` — default mode для всех `/run`; `/demo` всё равно доступен.
- Один `RunStore`; `Run.mode` различает live/demo; в истории — бейдж и фильтр по mode.
- `runs-demo` как отдельный каталог больше не нужен (новый проект).

### 7.5. Выход

- При активном прогоне `Ctrl+Q`/`/quit` — подтверждение.
- Выход не убивает поток; прогон помечается прерванным при следующем `recover()`.
- `Ctrl+C` сначала пытается отменить, а не выйти.

---

## 8. Два режима вывода

### 8.1. Что это

`output_mode` — настройка отображения результатов в ленте:

- `data` — только данные: карточка прогона + summary/коэффициенты/таблицы, без автоматических графиков. Явный `/charts` может показать графики, но только на текущую сессию — до смены режима или перезапуска. Выбор `data` в `/settings` (в том числе сохранение модалки) сбрасывает такой показ.
- `charts` — то же + графики, встроенные в ленту после summary.

Хранится в `data/state/tui.json`, меняется через `/settings` или `/settings output data|charts`; применяется сразу, в том числе перерисовывает уже показанные результаты.

`/charts` — сессионное действие, а не сохранённая настройка: набор принудительно раскрытых прогонов (`_forced_charts` в `TinvestTui`) живёт только в памяти и не пишется в запись чата. Видимость графиков всегда выводится из текущего `output_mode` и этого набора. Поэтому `data` приоритетнее явного `/charts`, а поле `entry.data["charts"]`, оставшееся в старых чатах, игнорируется: `data` не показывает графики, включая старые чаты.

### 8.2. Что получится на текущих экспериментах

| Эксперимент | `data`-режим покажет | Графики в `charts` |
|---|---|---|
| `distribution` | n_tickers, median_ann_vol, highest_vol_sector_group, base_r_squared, jarque_bera_reject_share | hist, QQ grid, boxplot, scatter |
| `volume` | n_tickers, коэффициенты A/B/C, p-values, Spearman median/share | 3 графика (децили, lead vol, коэффициенты) |
| `correlation` | mean_pair_corr, coef_b, p_value_b, low/high vol corr, n_pairs, compare | rolling corr, regimes, compare |
| `hypotheses` | таблица строк: test, n, median_p, reject_share, median_phi, half_life, persistent_share | ACF, reject share, weekday |
| `vol_forecast` | n_tickers, gate checks, AUC rv_21/logit/HGB, positive rate, flags | ROC, importance, calibration |

То есть `data`-режим — это компактные метрики и коэффициенты, а не «сырые» таблицы на тысячи строк.

### 8.3. Фидбек: имеет ли смысл

**Как режим представления — да, имеет.** Это дешёвая и полезная настройка: быстрый числовой скан без графиков vs визуальная диагностика. Она не требует менять runner, работает для demo/live, переключается на лету и хорошо ложится в `/settings`.

**Как фильтр экспериментов — сейчас нет.** Причины:

1. Все пять экспериментов возвращают `summary` (dict или list); каждый можно показать таблицей/коэффициентами. Нет ни одного «только графиков».
2. `Run` хранит только `summary` и `charts`. Полные таблицы (`DistributionTables.metrics`, `VolumeTables.coefficients`, `CorrelationTables.pairs`, `HypothesesTables.tests`, `VolForecast` gate/ROC) считаются, но **не сохраняются**: `run_experiment` возвращает только summary/charts.
3. Поэтому фильтр «оставить только табличные» оставит все пять — визуально ничего не изменится. Если искусственно пометить часть экспериментов как «только графики», мы скроем полезные числовые результаты.

**Что делать:**

- В v1 сделать `output_mode` режимом представления; добавить в каталог метаданные `output_modes: ("data", "charts")` для всех пяти — как шов на будущее.
- Не обещать полноценный табличный браузер. Если он нужен, это отдельный проект: сохранять таблицы в `Run.artifacts` (JSON/parquet с ограничением размера) или отдельным artifact-store, затем фильтровать эксперименты по `output_modes` и рендерить таблицы.
- Если хочется, чтобы `data`-режим был содержательнее уже сейчас, можно добавить в summary дополнительные агрегаты (например, top-N тикеров по волатильности), но это изменение аналитики, а не UI.

**Итог:** два режима оставляем, но называем их честно: «данные» и «данные + графики». Фильтрация экспериментов по ним — преждевременна; механизм закладываем, но в v1 все пять доступны в обоих режимах.

---

## 9. Настройки и темы

- `/settings` — модалка с секциями:
  - **Вывод:** `data` / `charts`.
  - **Тема:** `dark` / `light` / `ansi-dark` / `ansi-light`.
  - Возможно, «показывать время в ленте» — позже.
- `/settings output data|charts` и `/theme <name>` — прямые команды.
- Тема — нативный Textual `Theme` + `variables`; без `build_css`.
- Приоритет темы: `TINVEST_TUI_THEME` → `data/state/tui.json` → `dark`.
- `TEXTUAL_THEME` не используем, чтобы не было двух приоритетов.
- ANSI — встроенные `ansi-dark`/`ansi-light`; кастомную ANSI-тему не регистрируем (баг 8.2.8).
- `TINVEST_ASCII` — иконки/графики; `NO_COLOR` — графики (уже поддержано).
- Настройки меняются на лету; тема перекрашивает приложение, режим вывода перерисовывает результаты в ленте.

---

## 10. Изменения доменных контрактов

### 10.1. Отмена и режим прогона

- `runs/models.py`: `CANCELED = "canceled"`, `TERMINAL_STATUSES` включает его; `Run.mode`.
- `runs/service.py`: `CancelToken`, `cancel()`, `start(mode=...)`, `runners` mapping, обработка `RunCancelled`.
- `execution/runner.py`, `tui/demo.py`: параметр `cancel`.
- `analytics/cancel.py` + checkpoints в пяти analytics-модулях и `chart_specs`.
- `api/app.py`: `start` может принимать `mode` (по умолчанию live); статус `canceled` проходит как строка.
- `frontend/src/types.ts`, `ExperimentPage.tsx`: добавить `canceled` в тип и labels.
- `Run.to_dict`/`from_dict`: `mode` с default `"live"`.

### 10.2. `FieldSpec`

- Опциональные `group`, `help`, `visible_if`, `options`, `uppercase`.
- `correlation.compare` (boolean) и `correlation.ticker` (string, `visible_if={"compare": True}`, `uppercase=True`) — в каталог.
- `parse_field` — `step`-валидация (с `math.isclose` для float).
- Web: рендерить эти поля из каталога, убрать спецкейс `ExperimentPage`.
- Если web в этот PR не входит: временный `tui/catalog_adapter.py` с TODO, но не размазывать спецкейс по TUI.

### 10.3. Метаданные вывода

- `output_modes: ("data", "charts")` у эксперимента (все пять — оба).
- В v1 не фильтрует; в v2.1 — фильтр/таблицы.

### 10.4. Чего не меняем

- `RunStore`/`FileRunStore` API, `run.json` — кроме опционального `mode`.
- `render/` — без изменений в v1.
- Токен — только в CLI/env, не в UI/чатах.

---

## 11. Структура модулей

```text
src/backend/tinvest/tui/
├─ cli.py                 # --demo, --runs-dir, --chat; app.run(mouse=True)
├─ app.py                 # App, темы, биндинги, CommandHost, polling
├─ theme.py               # Theme, resolve, persist
├─ settings.py            # TuiSettings, load/save
├─ state.py               # TuiState (chat, experiment, params, run)
├─ chats.py               # Chat, ChatEntry, ChatStore, ChatController
├─ commands/
│  ├─ registry.py         # Command, COMMANDS, parse, help
│  ├─ completion.py       # completion имён/аргументов
│  └─ handlers.py         # CommandHost
├─ controllers/
│  ├─ runs.py             # RunController: start/cancel/poll/history/find
│  └─ transcript.py       # сборка записей чата
├─ widgets/
│  ├─ transcript.py       # VerticalScroll + записи
│  ├─ transcript_entry.py # command/note/info/experiment/run
│  ├─ run_card.py         # фазы, время, статус; summary/charts
│  ├─ composer.py         # Input + палитра + история
│  ├─ suggestion_list.py  # 5 строк, описание справа (команды и эксперименты)
│  ├─ param_form.py       # модальная форма из FieldSpec
│  ├─ settings_modal.py
│  ├─ chat_picker.py
│  ├─ history_modal.py
│  ├─ search_modal.py
│  ├─ help_modal.py
│  ├─ log_modal.py
│  └─ status_line.py
├─ design/
│  └─ text.py             # иконки, hint line, divider
├─ demo.py                # + cancel
└─ render/                # без изменений
```

- Никаких `screens/workbench.py`, `run_viewer.py`.
- `Transcript` — единственный скроллируемый контейнер ленты.
- `CommandHost` реализуется в `app.py`; реестр не импортирует Textual.
- `ChatController` сохраняет чат после команд/результатов; `RunController` не дублирует `RunService`.

---

## 12. Фазы

### Фаза 0. Контракты — ✅ выполнено

- `CancelToken`, `RunCancelled`, `RunService.cancel`, `Run.mode`, `canceled`, runners mapping.
- Checkpoints в runner/analytics/demo.
- `FieldSpec`/`output_modes`/`step` — решение и тесты.
- `api`/web labels для `canceled`.
- **Выход:** unit-тесты отмены и mode; старые тесты адаптированы.
- **Факт:** `CancelToken`/`RunCancelled`/`cancel_scope`; `canceled` в
  `TERMINAL_STATUSES`; `Run.mode`; `runners` mapping и `cancel()`; чекпоинты в
  пяти analytics-модулях, `chart_specs` и demo; `FieldSpec` + `step`; API
  `mode`/`POST /cancel`; web — только `canceled`/`mode`/лейблы и поля
  `compare`/`ticker` из каталога.

### Фаза 1. Каркас транскрипта — ✅ выполнено

- `App`, `Transcript`, `TranscriptEntry`, `Composer`, `StatusLine`, тема.
- Записи command/note/info/experiment/run; автоскролл; колесо мыши.
- `settings.py`, `Chat`/`ChatStore` (пока без команд).
- **Выход:** пустой чат с приветствием, можно писать заметки, колесо листает, тема переключается.
- **Факт:** `App` + `Transcript`/`Composer`/`StatusLine`, записи
  command/note/info/experiment/run/table, автоскролл, `VerticalScroll` для
  колеса; `settings.py`, `Chat`/`ChatStore` с атомарной записью.

### Фаза 2. Команды и чаты — ✅ выполнено

- Реестр, парсер, completion, палитра на 5 строк с описаниями.
- `/new`, `/chats`, `/rename`, `/experiment`, прямые команды экспериментов, `/help`, `/theme`, `/settings`, `/status`, `/doctor`, `/log`.
- `Ctrl+R` поиск; лестницы Esc/Ctrl+C.
- **Выход:** чаты создаются/переключаются/сохраняются; эксперименты выбираются с описаниями; поиск работает.
- **Факт:** реестр из 27 команд, `parse_command`, completion, палитра на 5
  строк с описанием справа; пикер экспериментов на том же `SuggestionList`;
  `Ctrl+R`, `n`/`N`, лестницы Esc/Ctrl+C; чаты `n`/`r`/`d` в пикере.

### Фаза 3. Параметры — ✅ выполнено

- `ParamForm` как модалка; `/params`, `/set`, `/params show`, `/params reset`.
- Валидация, `step`, `visible_if`, correlation.
- **Выход:** все 5 экспериментов; параметры редактируются; ошибки фокусируют поле.
- **Факт:** `ParamFormScreen` из `FieldSpec`: группы, `visible_if`,
  `uppercase`, `options`, `step`, `Select` тикера; ошибка остаётся в модалке и
  фокусирует первое невалидное поле.

### Фаза 4. Прогоны, отмена, demo — ✅ выполнено

- `RunController`, `/run`, `/demo`, `/stop`, polling, `RunCard`.
- Проверка токена/активного прогона, ошибки, recovery.
- `Ctrl+C`-отмена.
- **Выход:** demo/live в одном чате; отмена переводит в `canceled`; второй прогон блокируется.
- **Факт:** `RunController`, `/run`/`/demo`/`/stop`, polling 300 мс, `RunCard`
  с фазами/временем/статусом, `Ctrl+C`-отмена, recovery и подтверждение
  выхода при активном прогоне.

### Фаза 5. Результаты и режимы — ✅ выполнено

- Summary/графики inline; `data`/`charts`; resize; `/charts`; `/summary`.
- История/`/open`/`/clone`; вставка прошлых прогонов в ленту.
- **Выход:** переключение режимов перерисовывает результаты; старые прогоны открываются.
- **Факт:** summary/графики inline, `data`/`charts` с перерисовкой на лету,
  явный `/charts` с увеличенной высотой, `/summary`, `/history` (+`--mode`),
  `/open`, `/clone`, placeholder для удалённого прогона.

### Фаза 6. Полировка и удаление старого — ✅ выполнено

- `/settings` полностью; `NO_COLOR`/`TINVEST_ASCII`; поиск по всем записям; подсказки.
- Удалить старый `app.py`/`widgets/chart_panel.py`/вкладки; переписать `test_tui_app.py`.
- README: команды, клавиши, чаты, режимы, ограничения.
- **Выход:** AC1–AC18; `uv run pytest` зелёный; ручной smoke.
- **Факт:** `/settings` полностью; `NO_COLOR`/`TINVEST_ASCII`; старый
  `app.py` переписан, `widgets/form.py` и `widgets/chart_panel.py` удалены;
  `test_tui_app.py` переписан, `README` обновлён. `pytest`: 120 passed.

---

## 13. Критерии приёмки

| ID | Критерий |
|---|---|
| AC1 | Главный экран — транскрипт + composer; Workbench/вкладок/Run Viewer нет. |
| AC2 | Чат создаётся `/new <name>`, переключается `/chats`, переименовывается `/rename`; лента и контекст сохраняются между запусками. |
| AC3 | Эксперименты выбираются `/experiment` (пикер), `/experiment <id>` или прямой командой (`/volume` и т.п.); в палитре у эксперимента видно описание справа. |
| AC4 | `/run` и `/demo` работают в одной сессии; demo не требует токена; live без токена даёт понятную ошибку. |
| AC5 | `/stop` и `Ctrl+C` отменяют активный прогон; статус `canceled`; поток не убивается; UI показывает «останавливаю». |
| AC6 | `Ctrl+R` открывает поиск по чату/истории команд; `Enter`/`n`/`N` работают. |
| AC7 | Колесо мыши листает транскрипт и модалки; ни одно действие не требует мыши. |
| AC8 | `/settings` переключает `data`/`charts`; `data` не показывает графики (включая старые чаты с persisted `data.charts=true`), `charts` добавляет автоматически; явный `/charts` в `data` действует сессионно и сбрасывается сменой режима/перезапуском; переключение перерисовывает ленту. |
| AC9 | Все 5 экспериментов доступны в обоих режимах; параметры из `FieldSpec`; `compare`/`ticker` — из каталога; `step` валидируется. |
| AC10 | Summary и все 10 видов `ChartSpec` рендерятся в ленте; resize не ломает; ошибка рендера не роняет приложение. |
| AC11 | История: фильтры, `/open` вставляет прогон в ленту, `/clone` меняет контекст чата. |
| AC12 | Прогон сохраняется в `Run` с `mode`; старый `run.json` читается; `canceled` не ломает API/web. |
| AC13 | Тема `dark`/`light`/ANSI переключается; `TINVEST_TUI_THEME` побеждает; свой CSS-генератор отсутствует. |
| AC14 | Старый интерфейс удалён: нет `--classic`, `app_legacy`, вкладок, `ChartPanel`. |
| AC15 | 80×24 пригоден: composer/статус видны, лента скроллится, графики не ломают layout. |
| AC16 | Ошибки команд/чатов/истории/рендера не закрывают приложение. |
| AC17 | `uv run pytest` зелёный; `test_tui_render.py`/`test_runs_store.py` — регрессия. |
| AC18 | README обновлён: команды, клавиши, чаты, режимы, ограничения (таблицы/лог/отмена). |

---

## 14. Тесты

### Unit

- `parse_command`: аргументы, кавычки, алиасы, подкоманды, флаги.
- `complete_*`: команды, эксперименты с описаниями, ключи, темы, id.
- `resolve_short_id`: полный/префикс/неоднозначность.
- `CancelToken`/`RunService.cancel`: `canceled`, `finished_at`, нет traceback.
- `RunService.start(mode="demo"/"live")`: правильный runner, `Run.mode`.
- `Run.from_dict` старого `run.json` без `mode`.
- `ChatStore`: save/load/list/rename/delete; атомарность.
- `parse_field`: step, min/max, отрицательные, запятая.
- `settings`: output mode/theme persist.

### Textual Pilot

- старт, приветствие, composer, заметка;
- `/new`/`/chats`/`/rename`, переключение и сохранение;
- `/experiment` палитра с описаниями, выбор; прямая команда `/volume`; `/run volume`;
- `/params` модалка, валидация, `/set`;
- `/run` demo, `RunCard` фазы, summary;
- `/stop`/`Ctrl+C` — `canceled`;
- `/demo` в live-сессии;
- `data`/`charts` переключение и перерисовка (по рендеру карточки, не только по флагу);
- Settings-модалка: сохранение `data` сбрасывает сессионный `/charts`;
- старый чат с `entry.data["charts"] = true` в `data` не показывает графики;
- `/open`/`/clone`;
- `Ctrl+R` поиск;
- 80×24, ресайз;
- старая палитра Textual отключена.

### Ручной smoke

- Реальный терминал: колесо мыши, `Ctrl+R`, `Ctrl+C`-отмена, `Ctrl+Q`, 80×24, light/dark/ansi, `NO_COLOR`, `TINVEST_ASCII`, demo/live.

---

## 15. Риски

| Риск | Вероятность | Смягчение |
|---|---|---|
| Отмена требует правок в пяти analytics-модулях | Высокая | `CancelToken` + coarse checkpoints (per-ticker/per-window/per-chart); честный текст «после текущего шага»; unit-тесты. |
| Чаты и `run_id` рассинхронизируются | Средняя | Store рядом с runs; placeholder при отсутствии; атомарная запись; тест перезапуска. |
| Транскрипт тормозит на длинных графиках | Средняя | Ограниченная высота графиков; рендер по завершении; не перерисовывать на каждом тике. |
| Колесо мыши конфликтует с фокусом/выделением | Средняя | `VerticalScroll`, `can_focus=False` у записей; ручной smoke; клики не обязательны. |
| Data-режим воспримут как табличный браузер | Средняя | Явный текст в help/README: только summary; полные таблицы не сохраняются. |
| `canceled` ломает API/web | Средняя | Обновить тип/labels; строка статуса обратно совместима. |
| `FieldSpec` затрагивает web | Средняя | Отдельный коммит; TUI-адаптер как fallback. |
| Поиск по Rich-контенту неполный | Средняя | Индексировать текст записей и summary, а не пиксели; явно указать, что графики не ищутся. |
| Цвета `render_summary`/`render_chart` — ANSI, не из темы | Низкая | v1 принять; v2.1 — опциональный параметр палитры с сохранением текущего вывода. |
| Scope creep (compare/presets/export) | Высокая | Non-goals §16; v2.1. |

---

## 16. Non-goals v1

- Workbench, боковая колонка, вкладки, отдельный Run Viewer.
- `--classic`, `app_legacy`, поддержка старого интерфейса.
- Полное сохранение аналитических таблиц и табличный браузер.
- Фильтрация экспериментов по `data`/`charts` (механизм закладываем, но все пять доступны).
- Compare/presets/export/config.
- `auto`-тема и кастомные JSON-темы.
- Мышиные клики как обязательный способ; только колесо.
- Исторический лог прогона (только `error`).
- Токен в чате/настройках.
- Новые эксперименты/метрики.

---

## 17. Решения по умолчанию

1. **Транскрипт — единственный экран**; результаты inline.
2. **Чаты** — `data/state/chats`, имя через `/new`; последний чат открывается при старте.
3. **`Ctrl+R` — поиск** по текущему чату и истории команд.
4. **`Ctrl+C` — отмена прогона**, иначе очистка/выход.
5. **`/demo` — per-run**; `--demo` — default mode; один run store.
6. **Отмена кооперативная**, статус `canceled`; без убийства потока.
7. **`data`/`charts` — представление**, не фильтр; все пять экспериментов в обоих.
8. **Старый UI удаляется**; без legacy.
9. **Нативный Textual `Theme`**, `dark`/`light`/ANSI.
10. **Мышь включена** для колеса; клики не нужны.

---

## 18. Чек-лист передачи агенту

1. Прочитать этот план; при расхождении с предыдущими планами приоритет у этого документа.
2. Зафиксировать `git diff`, не делать reset/clean.
3. `cd src/backend && uv run pytest -q` — базовая линия.
4. Фаза 0: отмена/mode/статус/FieldSpec — отдельными коммитами.
5. Каждая фаза — зелёные тесты + ручной запуск.
6. Не менять `RunStore` API и `run.json` ломающим образом.
7. Не добавлять Workbench/Run Viewer/`--classic`.
8. Проверить колесо мыши, `Ctrl+R`, `/stop`, `/demo`, `/new` на реальном терминале.
9. Обновить README и этот план, если решения изменятся.

---

## 19. Статус реализации

Реализованы фазы 0–6: контракты отмены и `mode`, транскрипт с composer и
палитрой, чаты, команды и completion, модальные параметры, прогоны с polling и
отменой, inline-сводки/графики и два режима вывода. Старый Workbench удалён:
`tui/app.py` переписан, `widgets/form.py` и `widgets/chart_panel.py` удалены,
`ENABLE_COMMAND_PALETTE = False`.

Ключевые файлы:

```text
tinvest/common/cancel.py        CancelToken, RunCancelled, cancel_scope
tinvest/analytics/cancel.py     check_cancel для чекпоинтов
tinvest/runs/{models,service}.py canceled, mode, runners, cancel()
tinvest/tui/{settings,chats,theme,params}.py
tinvest/tui/commands/{registry,completion}.py
tinvest/tui/controllers/{runs,transcript}.py
tinvest/tui/widgets/*           transcript, run_card, composer, suggestion_list, модалки
```

Отличия от плана (осознанные, без изменения поведения для пользователя):

1. Лента сохраняется атомарно сразу после каждой мутации, без debounce 0.2 с:
   документ крошечный, а потеря последней записи при падении хуже лишней записи.
2. `/charts <Tab>` подсказывает короткие id прогонов, а заголовки графиков идут
   в описании справа; сам обработчик принимает id прогона, как в §4.2.
3. Примитивы отмены вынесены в `common/cancel.py`; `execution/cancel.py` и
   `analytics/cancel.py` — тонкие ре-экспорты. Иначе импорт `RunService` тянул
   matplotlib в `--demo` через циклический импорт.
4. `RunService` передаёт `cancel=` только если сигнатура runner его принимает:
   старые runners и сторонние адаптеры продолжают работать.
5. Видимость графиков не пишется в запись чата: `data` приоритетнее явного
   `/charts`, `/charts` живёт в сессионном наборе `_forced_charts` и
   сбрасывается сменой режима/перезапуском, а persisted `entry.data["charts"]`
   из старых чатов игнорируется.

Проверка: `.venv/bin/python -m pytest -q` — 122 passed; `tests/test_tui_app.py`
переписан под транскрипт; добавлены `test_tui_commands.py`, `test_runs_cancel.py`,
`test_tui_cli.py`; frontend собирается (`npm run build`). Headless smoke
покрывает demo/live, `/stop` и `Ctrl+C`, `/new`/`/chats`, `data`/`charts`
(включая сессионный `/charts`, старый persisted-флаг и переключение через
Settings-модалку — с проверкой отрендеренной карточки, а не только флагов),
темы, 80×24 и `Ctrl+R`. Ручной smoke в реальном терминале (колесо мыши, PTY)
остаётся за человеком: в среде агента PTY недоступен.

Web затронут только в объёме контрактов §10.1–10.2: `canceled` и `mode` в
типах/лейблах, поля `compare`/`ticker` из каталога вместо спецкейса
`ExperimentPage`. Визуального редизайна web не было.
