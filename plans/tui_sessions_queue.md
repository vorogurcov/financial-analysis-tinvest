# TUI: ← на экран сессий, очередь прогонов и настройки в стиле dsh-TUI

**Статус:** реализовано 2026-12-12. Фазы 0–5 выполнены (фаза 6 — опциональный авто-возврат — не делалась). Тесты: полный `pytest` зелёный.
**База:** tinvest `1ae966d`, dsh-TUI `b4dfb575`.
**Аудитория:** исполняющий агент. Документ самодостаточен: решения, факты о коде, фазы, тесты и критерии приёмки.

---

## 0. Решения

| # | Решение | Почему так |
|---|---|---|
| 1 | `←` на пустом composer открывает **экран сессий** (`ChatPicker`), а не эксперименты | В dsh-TUI `←` на пустом prompt вызывает `backgroundCurrent()` и открывает **менеджер сессий** (`PromptInput.tsx:3251`, `Chat.tsx:1378-1398`, команда `/bg`). Аналог сессии в tinvest — чат, а не эксперимент |
| 2 | `←` при непустом composer двигает каретку | Пользователь не должен терять привычное поведение `Input`; курсор важнее навигации, когда есть текст |
| 3 | Прогоны ставятся в **очередь**, исполняется **один** за раз | Сессии должны «жить» параллельно, но CPU/pandas/scipy и ClickHouse-клиент не любят параллельные прогоны. Очередь даёт эффект нескольких сессий без рисков конкурентности |
| 4 | Переключение чатов **не блокируется** | Результат привязан к `Run.chat_id`, а не к «текущему» чату; уход из чата не мешает прогону |
| 5 | «Выход» = уход из чата. Закрытие приложения — вне области | Пользователь явно исключил сценарий закрытия TUI. Отдельный worker-процесс не делаем |
| 6 | Переименование экспериментов (алиасы) **не делаем** | Не связано с задачей; ломает глобальность каталога и снапшоты `title` в записях чата |
| 7 | Экран настроек переводится на **строчный стиль dsh-TUI** с автосохранением | Явное требование: перенести стиль настроек и выбора значений |
| 8 | Тема остаётся **строкой в настройках**, дефолт — `dark` | Так проще и ближе к dsh-TUI; дефолт уже `dark` в `TuiSettings` и `theme.py` |
| 9 | Никакого `ExperimentManager`, сайдбара и второго экрана экспериментов | v2-план запрещает боковую колонку; `/experiment` остаётся как есть |
| 10 | Параллельное исполнение (несколько прогонов одновременно) **не делаем** | Очередь сериализует исполнение; отдельный проект при реальной необходимости |

Терминология: **сессия = чат** (`Chat`). В UI пишем «Сессии», команда остаётся `/chats` (можно добавить алиас `/sessions`, но не обязательно).

---

## 1. Факты о текущем коде (проверено)

- `App.BINDINGS` не содержит `left`/`right` (`tui/app.py`, блок `BINDINGS`). Приоритетные биндинги приложения уже используются для `up/down/tab/escape`.
- `Composer` — наследник `Input`; `Input` владеет `left` (`textual/widgets/_input.py:76`). Биндинг приложения без `priority=True` до клавиши не доберётся.
- `RunController` знает **один** активный прогон: `active_id`, `cancel_requested`, `poll()` (`tui/controllers/runs.py`).
- `RunService` — **single-flight**: `start()` бросает `RuntimeError("Another experiment is already running")` (`runs/service.py:110-112`), `cancel()` принимает только активный id (`:203`).
- `Run` **не хранит чат** (`runs/models.py:84-110`); связь «прогон → чат» есть только в `ChatEntry.run_id` (`tui/chats.py:30`). После перезапуска её не восстановить.
- `Run.status == "queued"` уже существует (`runs/models.py:18`), `RunCard` уже умеет его рисовать (`tui/widgets/run_card.py:26`), `status_label` даёт «в очереди» (`tui/design/text.py`).
- `ACTIVE_STATUSES = {queued, preparing_sample, running}` (`runs/models.py:25`). `recover()` помечает **все** активные прогоны мёртвого процесса как `ERROR` (`runs/service.py:214-236`). Это **убьёт очередь** при рестарте, если не поправить.
- `_owned_by_live_process()` для своего pid возвращает `run.id == self._active_id` (`runs/service.py:411`) — при очереди это надо перепроверить.
- API `POST /api/runs` превращает `RuntimeError` в 409 (`api/app.py:110-111`); `POST /api/runs/{id}/cancel` отдаёт 409, если прогон не активен (`api/app.py:149`).
- `ChatPicker` — `ModalScreen[ChatAction | None]`, `OptionList`, клавиши `n/r/d`, double-delete (`tui/widgets/chat_picker.py`). `OptionList` умеет `replace_option_prompt_at_index` — можно обновлять строки без сброса подсветки.
- `SettingsScreen` — два `Select` + кнопки «Сохранить/Отмена» (`tui/widgets/settings_modal.py`). Тест импортирует класс из этого модуля (`tests/test_tui_app.py:21`) — **сохранить имя класса и модуль**, иначе упадёт весь модуль тестов.
- `_set_output_mode` и `_apply_theme` — `async`, потому что пишут сообщения в ленту и перерисовывают карточки (`tui/app.py:1676-1716`). Для автосохранения нужен синхронный «применить + сохранить».
- `theme_choices()` смешивает алиасы и встроенные имена: `dark` и `textual-dark` — одна тема. Цикл по нему даст визуальные дубликаты и недостижимые опции.
- В проекте есть ASCII-режим (`TINVEST_ASCII`, `is_ascii()`, `Glyphs`); `ChatPicker` уже использует `is_ascii()` для маркера.
- Тесты TUI: `tests/test_tui_app.py` (headless Textual), `test_tui_commands.py`, `test_tui_render.py`, `test_api_app.py`. Команда прогона: `uv run pytest` из `src/backend`.

**Важно:** рабочее дерево может быть dirty. Не делать `git reset`, `git clean`, `git checkout -- .`.

---

## 2. Архитектура очереди

### 2.1 Модель

- Очередь — это **записи прогонов в store** со статусом `queued`. Отдельного `queue.json` нет.
- В каждый момент **один** прогон исполняется (`_active_id`), остальные ждут в `queued`.
- Порядок — FIFO по `(created_at, id)`. Заложить место под будущий round-robin, но в v1 не реализовывать.
- `queued`-прогон сразу отображается карточкой в ленте своего чата: `RunCard` покажет «в очереди».
- Очередь переживает перезапуск, потому что `queued` — это персистентные записи.

```
чат A: /run volume        → Run #1 queued → executing → done
чат B: /run correlation   → Run #2 queued ───────────→ executing → done
```

### 2.2 `Run` — добавить владельца

`runs/models.py`:

```python
@dataclass
class Run:
    ...
    chat_id: str | None = None   # новое поле, рядом с mode
```

- `to_dict()` / `from_dict()` — добавить `chat_id` (у старых записей `None`).
- `SCHEMA_VERSION` поднять до `2`.
- `to_summary_dict()` наследует поле автоматически.
- API-прогоны создаются с `chat_id=None`; экран сессий их игнорирует.

### 2.3 `RunService`: `enqueue()` + `advance()`

Разделить создание записи и запуск потока.

```python
def enqueue(self, *, experiment, token, params, sample, mode=None, chat_id=None) -> Run:
    """Создать queued-прогон, ничего не исполняя."""
    with self._lock:
        run = Run(..., status=QUEUED, chat_id=chat_id, ...)
        self._store.save(run)
        self._cache[run.id] = run
        self._pending_tokens[run.id] = token
    return run

def advance(self) -> Run | None:
    """Запустить самый старый queued, если ничего не исполняется."""
    with self._lock:
        if self._active_id is not None:
            return None
        queued = sorted(
            (r for r in self._store.list(limit=None) if r.status == QUEUED),
            key=lambda r: (r.created_at, r.id),
        )
        if not queued:
            return None
        run = queued[0]
        token = self._pending_tokens.pop(run.id, None) or self._token_provider()
        cancel = CancelToken()
        self._tokens[run.id] = cancel
        self._active_id = run.id
        self._cache[run.id] = run
    threading.Thread(target=self._execute, kwargs={...}, daemon=True, name=f"tinvest-run-{run.id[:8]}").start()
    return run

def start(self, ...):           # API / обратная совместимость
    run = self.enqueue(...)
    self.advance()
    return run
```

Требования:

- `_pending_tokens: dict[str, str]` — токен не пишется в `run.json` (секрет), только в память.
- В конструктор `RunService` добавить `token_provider: Callable[[], str] | None = None` (дефолт — `lambda: os.getenv("TINVEST_TOKEN", "")`). Он нужен для `queued`-прогонов, переживших рестарт: их токен в памяти уже потерян. Для live-прогонов без токена — сразу `ERROR` с внятным сообщением, без падения.
- `_execute()` в `finally` после очистки `_active_id` **вне лока** вызывает `self.advance()` (обернуть в `try/except` + `logger.exception`, чтобы смерть следующего запуска не убивала поток).
- `cancel(run_id)`:
  - активный → `token.cancel()`, `_cancelling.add`, `True`;
  - `queued` → сразу `status=CANCELED`, `finished_at`, `message="Отменено до запуска"`, persist, `self._pending_tokens.pop(run_id, None)`, `True`;
  - иначе `False`.
- `queued() -> list[Run]` — все `queued`, отсортированные по `(created_at, id)`.
- `active()` остаётся один (исполняющийся).
- `get()` для queued-прогона читает store; это уже работает.
- Поток `daemon=True` — закрытие процесса убивает исполнение; этот сценарий вне области.

### 2.4 `recover()` и рестарт

Сейчас `recover()` убьёт очередь. Исправить:

1. `queued` — **не трогать** (они продолжат очередь).
2. `preparing_sample` / `running` без живого владельца — как сейчас `ERROR` (закрытие приложения вне области), либо опционально вернуть в `queued` (см. §6).
3. `_owned_by_live_process()` для своего pid: при очереди активен только `_active_id`, поэтому условие остаётся корректным; для `queued` мы вообще не доходим.
4. После `recover()` вызывающий код вызывает `advance()`, чтобы очередь продолжилась:
   - TUI: в `on_mount` после `service.recover()`;
   - API: в `create_app()` (или в фабрике `api/runs.py`) после создания сервиса и recovery — либо в самом `recover()`, если тесты не против; тогда явно задокументировать.
5. Тест: `recover()` не портит `queued`, портит только мёртвый `running`.

### 2.5 API

- `POST /api/runs` теперь принимает второй прогон и возвращает его `run_id` со статусом `queued` (второй прогон не исполняется сразу). 409 «another experiment is running» больше не возникает; ветку `except RuntimeError` можно оставить для прочих случаев.
- `POST /api/runs/{id}/cancel` должен успешно отменять и `queued` (сообщение 409 поменять на «not active or queued»).
- `GET /api/runs/active` не меняется (один исполняющийся).
- Добавить в ответ `POST /api/runs` поле `status` (необязательно, но полезно клиенту).
- Тест на второй `POST`: принят, `status == "queued"`, исполняется только первый.

### 2.6 `RunController`: несколько наблюдаемых прогонов

`tui/controllers/runs.py` переписать:

```python
class RunController:
    def __init__(self, service, *, on_update, on_finish): ...
    def enqueue(self, *, experiment, token, params, sample, mode, chat_id) -> Run:
        run = self.service.enqueue(...)
        self.watch(run)
        self.service.advance()
        return run
    def watch(self, run: Run) -> None: ...
    def poll(self) -> list[Run]: ...        # по всем watched, вызывает on_update/on_finish
    def cancel(self, run_id: str) -> bool: ...
    def active(self) -> Run | None: ...     # service.active()
    def queued(self) -> list[Run]: ...      # service.queued()
    def active_for(self, chat_id: str) -> Run | None
    def queued_for(self, chat_id: str) -> list[Run]
    @property
    def is_active(self) -> bool
    @property
    def cancel_requested_ids(self) -> set[str]
```

- `watch()` — только нетерминальные прогоны; `poll()` снимает с наблюдения терминальные.
- В `poll()` не дёргать `on_update` для прогона, у которого не изменились `(status, updated_at)` — иначе карточки перерисовываются 3 раза в секунду впустую.
- `cancel_requested_ids` — множество id, а не один флаг.
- `last_id` можно оставить для `/open` без id.

Таймер опроса — **постоянный** на всё время жизни приложения (`set_interval(0.3, self._poll_tick)` в `on_mount`, стоп в `on_unmount`), а не «пока есть активный прогон». Это упрощает очередь.

### 2.7 TUI: старт, роутинг, статус

`tui/app.py`:

- `_start_run()`:
  - убрать проверку `self.run_controller.is_active` (больше не отказ);
  - `run = self.run_controller.enqueue(..., chat_id=chat.id)`;
  - `await self._add_entry(run_entry(run.id, run.mode))`;
  - `_card_for(run.id)` → `set_run(run)` (карточка сразу «в очереди»);
  - `_update_status()`.
- `_on_run_update(run)`:
  - если `run.chat_id == self.chats.current.id` — обновить карточку (если она в текущей ленте), `card.cancel_requested = run.id in controller.cancel_requested_ids`;
  - всегда `_update_status()`.
- `_on_run_finish(run)`:
  - **не** останавливать polling;
  - если прогон из текущего чата — `self.chats.touch()`, обновить карточку;
  - если из другого — `queue_message("info", f"«{chat_name}»: {run.experiment} — {status_label(run.status)}")` в текущую ленту (имя чата получить через `ChatStore`/новый `ChatController.name_of(chat_id)`; если чат удалён — `run.chat_id[:8]`);
  - `_update_status()`.
- `_update_status()`:
  - `active = self.run_controller.active()`;
  - `current_active = active if active and active.chat_id == chat.id else None`;
  - `background = active if active and active.chat_id != chat.id else None`;
  - `queued = len(self.run_controller.queued_for(chat.id))`;
  - передать в `StatusLine.set_state(...)` новые поля `queued`, `background`.
- `StatusLine` (`tui/widgets/status_line.py`): добавить `queued: int = 0`, `background: Any = None`; в строку добавить `+N в очереди` и `фон: <чат> <эксперимент>`. Следить за длиной: строка однострочная и обрезается визуально.
- `_after_chat_open()` / `_rebuild_transcript()`: после построения ленты поставить на наблюдение все нетерминальные прогоны из записей чата:
  ```python
  for entry in chat.entries:
      if entry.kind == "run" and entry.run_id:
          run = self.service.get(entry.run_id)
          if run is not None and not run.is_terminal:
              self.run_controller.watch(run)
  ```
- `_ensure_run_entry()` (путь `/open`) — тоже `watch()`, если прогон нетерминальный.
- `_card_for()` не меняется (карточка ищется в текущей ленте; этого достаточно).
- Убрать `_blocked_by_active()` и все вызовы: `_apply_chat_action` (switch/new) и `cmd_new`. Переключение и создание чата во время прогона разрешены.
- `_confirm_exit()`: текст обновить под очередь: «Выйти? Активный прогон будет прерван, очередь сохранится до следующего запуска» (счётчик `queued`). Сценарий закрытия приложения вне области, но текст не должен врать.

### 2.8 `/stop` и Ctrl+C

- `/stop` без аргументов — отменить **прогон текущего чата**:
  - если в текущем чате есть исполняющийся — `controller.cancel(run.id)`, `_mark_cancelling(run)`;
  - иначе если есть `queued` в этом чате — отменить их (или первый; выбрать «все текущего чата» и написать, сколько отменено);
  - иначе — «В этом чате нет прогонов; активен прогон другого чата».
- `/stop <id|prefix>` — отменить конкретный прогон (использовать `resolve_short_id`); работает и для `queued`, и для активного.
- Ctrl+C (`action_interrupt`) — та же логика для текущего чата; **не** отменять чужой фоновый прогон. Если в текущем чате прогонов нет — прежнее поведение (очистка composer / двойное нажатие = выход).
- `_mark_cancelling()` принимает `run`/`run_id`, а не «активный».

### 2.9 Уход из чата

Ничего дополнительно не делать: блокировка снимается, прогон живёт в сервисе, карточка лежит в ленте своего чата. При возврате в чат `_rebuild_transcript()` строит карточку из store с актуальным статусом.

---

## 3. `←` и экран сессий

### 3.1 Триггер

- В `App.BINDINGS` добавить:
  ```python
  Binding("left", "open_sessions", "", show=False, priority=True),
  ```
- `check_action`:
  ```python
  if action == "open_sessions":
      composer = self.safe_query(Composer)
      return bool(
          not self._modal_open()
          and composer is not None
          and composer.has_focus
          and not composer.value
      )
  ```
  При `False` Textual проваливает клавишу в `Input` — каретка двигается штатно. Это проверено: `run_action` при `check_action == False` возвращает `False`, и событие идёт дальше.
- Не перехватывать `left` в `Composer._on_key`. Не вызывать `action_open_sessions()` напрямую из обработчика (тогда `check_action` не выполнится). Только биндинг приложения.
- `shift+left` и `ctrl+left` — отдельные клавиши, их это не затрагивает.
- Палитра при пустом composer и так скрыта; отдельная проверка не нужна. Модалка — нужна (см. выше).
- `action_open_sessions()` открывает `ChatPicker` (см. §3.2) с текущими данными и `self._on_chat_action`.

### 3.2 Экран сессий

Доработать `tui/widgets/chat_picker.py` (не создавать новый виджет):

```
╭─ Сессии ───────────────────────────────────────────────────────╮
│ ❯ research-1   volume · ⠋ 00:07 · 42 записи · 12.12 14:55      │
│   research-2   correlation · в очереди +2 · 18 записей · 14:40 │
│   main         — · 3 записи · 12.12 13:02                      │
│                                                                │
│ Enter открыть · n новая · r переименовать · d удалить · Esc    │
╰────────────────────────────────────────────────────────────────╯
```

- Оставить `OptionList`; строка — `Text` с колонками фиксированной ширины (`clip` из `design/text.py`): имя, эксперимент, статус, записи, время.
- Маркер фокуса `❯` — через `is_ascii()` (`>` в ASCII), как уже сделано для `●`.
- Статус:
  - активный прогон чата: `⠋ {experiment} {duration}` (ASCII: `|`);
  - очередь: `в очереди +N`;
  - иначе `—`.
- Данные передавать снаружи, чтобы виджет оставался тупым:
  ```python
  ChatPicker(
      chats, current_id=...,
      runs_by_chat=...,          # dict[str, ChatRunState]
      state_provider=callable,   # для live-обновления
  )
  ```
- Live-обновление: `set_interval(0.5, self._refresh_rows)` в `on_mount`, остановка в `on_unmount`. Обновлять через `replace_option_prompt_at_index`, чтобы не сбрасывать выделение.
- Размер: шире текущего (`width: 100`, `max-width: 95%`, `max-height: 80%`), высота по числу чатов.
- Клавиши `n/r/d` и двойное `d` не менять — на них есть тесты.
- `Esc`/Enter — как сейчас.
- `/chats` продолжает открывать этот же экран; `←` — просто ярлык.

---

## 4. Настройки в стиле dsh-TUI

### 4.1 Экран

Переписать `tui/widgets/settings_modal.py` **на месте**, сохранив имя модуля и класса `SettingsScreen` (иначе упадёт импорт во всём `tests/test_tui_app.py`).

```
╭─ Настройки ──────────────────────────────────────╮
│ ❯ Режим вывода                        charts     │
│   Данные и графики в ленте                        │
│                                                  │
│   Тема                                dark       │
│   Нативная тема Textual                          │
│                                                  │
│ ↑↓ навигация · ←→ сменить · Esc закрыть          │
╰──────────────────────────────────────────────────╯
```

- `ModalScreen[None]`; клавиатурой владеет экран, дочерних фокусируемых виджетов нет.
- `BINDINGS`: `escape`, `up`, `down`, `left`, `right`, `enter`.
- Тело — один `Static`, который перерисовывается целиком: `❯` на фокусной строке, значение справа, описание приглушённым, пустая строка между полями.
- Модель строки:
  ```python
  @dataclass(frozen=True)
  class SettingsRow:
      key: str
      label: str
      description: str
      options: tuple[str, ...]
      current: Callable[[], str]
      apply: Callable[[str], None]
  ```
- `action_cycle(direction)`: `index = options.index(current())`, `next = options[(index + direction) % len(options)]`, `apply(next)`, перерисовать. Направление `-1` для `left`, `+1` для `right`/`enter`.
- Автосохранение: `apply` — синхронный метод приложения, который валидирует, пишет `tui.json`, обновляет карточки/статус. Кнопок «Сохранить/Отмена» нет; `Esc` просто закрывает.
- Тема — строка; `options = THEME_CHOICES` (4 штуки). Если текущая тема не входит в список (например, `nord`), вставить её первой. Значение показывать через `display_theme(self.theme)`, хранить алиас.
- Описания режимов вывода взять из `commands/completion.py` (`OUTPUT_MODES`), чтобы не дублировать текст.
- ASCII: `❯` → `>`.
- Фокус на теме для `/theme` без аргументов: конструктор `focus="theme"` (индекс строки).

### 4.2 Синхронное применение

В `tui/app.py` разделить:

```python
def set_output_mode_now(self, mode: str) -> None:
    """Валидация + persist + перерисовка карточек + статус. Без сообщений."""

def set_theme_now(self, name: str) -> None:
    """Валидация + persist + self.theme + статус. Без сообщений."""

async def _set_output_mode(self, mode: str, *, quiet: bool = False) -> None:
    self.set_output_mode_now(mode)
    if not quiet:
        await self._message("info", f"Режим вывода: {self.settings.output_mode}.")

# аналогично _apply_theme
```

Экран вызывает `set_output_mode_now` / `set_theme_now`. Команды `/settings output ...`, `/settings theme ...`, `/theme <name>` продолжают работать через async-обёртки.

### 4.3 Удаление старого

- Убрать `SettingsResult` и `App._on_settings_saved`; `cmd_settings` больше не ждёт результата.
- `/theme` без аргументов → `cmd_settings` с фокусом на теме. После этого `ChoicePicker` остаётся без потребителей — проверить `grep -rn "ChoicePicker"` и удалить `tui/widgets/choice_picker.py`, если он больше нигде не используется.
- `Select` из `settings_modal.py` уходит; проверить, что импорт `Select` не остался неиспользуемым в тестах.

---

## 5. Фазы

Каждая фаза заканчивается зелёным `uv run pytest` (из `src/backend`). Не переходить к следующей, если упали тесты.

### Фаза 0. `←` на экран сессий (быстрый результат)

- `tui/app.py`: `Binding("left", "open_sessions", priority=True)`, `check_action`, `action_open_sessions`.
- `design/text.py`: `hint_line()` → добавить `← сессии`.
- `widgets/help_modal.py`: `KEY_ROWS` → строка про `←`.
- Тесты: пустой composer → `ChatPicker`; с текстом → каретка; при модалке — не открывается.
- README: таблица клавиш.
- Оценка: 1–2 часа.

### Фаза 1. Очередь в сервисе

- `runs/models.py`: `chat_id`, `SCHEMA_VERSION=2`, `to_dict`/`from_dict`.
- `runs/service.py`: `enqueue`, `advance`, `queued`, `_pending_tokens`, `token_provider`, `cancel` для queued, `recover` не трогает queued, `advance` после завершения, `start = enqueue + advance`.
- `runs/service.py` / `tui/cli.py` / `api/runs.py`: передать `token_provider` (для CLI — `load_token`, для API — чтение env; дефолт в сервисе).
- `api/app.py`: обновить текст 409 для cancel; `POST /api/runs` больше не 409 при занятом сервисе.
- `tui/cli.py`/`api`: после `recover()` вызвать `advance()`.
- Тесты: `tests/test_runs_queue.py` (см. §7).
- Оценка: 1–1,5 дня.

### Фаза 2. Переключение чатов и фоновые прогоны

- `tui/controllers/runs.py`: новая модель наблюдения (§2.6).
- `tui/app.py`: `_start_run`, `_on_run_update`, `_on_run_finish`, `_poll_tick`, `_update_status`, `on_mount`/`on_unmount`, `_after_chat_open`, `_ensure_run_entry`, `_mark_cancelling`, `cmd_stop`, `action_interrupt`, `_confirm_exit`.
- `tui/widgets/status_line.py`: `queued`, `background`.
- `tui/chats.py`: `ChatController.name_of(chat_id)` (для уведомлений); при необходимости — `touch_chat`.
- Убрать `_blocked_by_active` и вызовы (`_apply_chat_action`, `cmd_new`).
- Тесты: второй прогон в очередь; переключение во время прогона; завершение в правильном чате; `/stop` по чату.
- Оценка: 1 день.

### Фаза 3. Экран сессий

- `tui/widgets/chat_picker.py`: статусы, live-обновление, размер, `❯`, ASCII.
- `tui/app.py`: передавать `runs_by_chat`/`state_provider` в `ChatPicker` (и из `cmd_chats`, и из `action_open_sessions`).
- Тесты: строки показывают running/queued; `n/r/d` не сломаны.
- Оценка: 0,5–1 день.

### Фаза 4. Настройки

- `tui/widgets/settings_modal.py`: строчный экран (§4).
- `tui/app.py`: `set_output_mode_now`, `set_theme_now`, `cmd_settings`, `cmd_theme`, удаление `_on_settings_saved`.
- Удалить `tui/widgets/choice_picker.py`, если не используется.
- Тесты: цикл output_mode, цикл темы, автосейв при `Esc`, файл `tui.json`.
- Оценка: 0,5–1 день.

### Фаза 5. Документация и полировка

- `README.md`: клавиши, `/settings`, `/stop [id]`, очередь.
- `help_modal.KEY_ROWS`, `hint_line`.
- `plans/tui_redesign.md`: короткая запись «Ревизия 3» — `←` на сессии, очередь; ссылка на этот документ.
- ASCII-проверка всех новых маркеров.
- Прогон полного набора тестов.
- Оценка: 0,5 дня.

### Фаза 6 (опционально). Авто-возврат прерванного

Если нужно, чтобы после аварийного закрытия работа не терялась: в `recover()` для мёртвого `running`/`preparing_sample` ставить `status=QUEUED`, `started_at=None`, `error=None` вместо `ERROR`, затем `advance()`. Риск: если прогон стабильно роняет процесс, получится цикл. Ограничить одной попыткой (поле `attempts` или флаг). Сценарий закрытия приложения вне области — делать только по явному запросу. Оценка: 2–3 часа.

---

## 6. Тесты

### 6.1 Сервис / API

`tests/test_runs_queue.py` (новый):

1. `enqueue` создаёт `queued`, ничего не исполняет.
2. `advance` запускает самый старый, второй остаётся `queued`.
3. По завершении первого `advance` запускает второй.
4. `cancel` queued → `CANCELED`, поток не создавался.
5. `cancel` активного → кооперативная отмена (как сейчас).
6. `recover` не трогает `queued`; мёртвый `running` → `ERROR`.
7. `recover` + `advance` после рестарта продолжает очередь (с `token_provider`).
8. `Run.chat_id` переживает `to_dict`/`from_dict`; старый JSON без поля читается.
9. API: второй `POST /api/runs` принят со статусом `queued`; `POST /api/runs/{id}/cancel` отменяет queued.

### 6.2 TUI

`tests/test_tui_app.py`:

1. `test_left_on_empty_composer_opens_sessions` — `pilot.press("left")`, экран `ChatPicker`.
2. `test_left_with_text_moves_caret` — composer.value = `/run`, `press("left")`, экран не `ChatPicker`, `cursor_position` уменьшился.
3. `test_left_does_not_open_while_modal_open` — открыть `/chats`, `press("left")`, всё ещё `ChatPicker`.
4. `test_second_run_in_chat_is_queued` — два `/demo` подряд на **медленном/управляемом** runner (иначе первый успеет завершиться): первый исполняется, второй `queued`; после завершения первого второй становится `running`/`done`.
5. `test_switch_chat_while_run_active` — `slow_runner`, `/run`, переключение чата не блокируется, прогон завершается, карточка в исходном чате с финальным статусом.
6. `test_run_finish_notifies_current_chat` — завершение прогона другого чата даёт info-сообщение в текущей ленте.
7. `test_stop_cancels_only_current_chat` — активный прогон в A, `/stop` в B не отменяет A; `/stop` в A отменяет.
8. `test_session_screen_shows_running_and_queued` — строки содержат `⠋`/`в очереди`.
9. `test_settings_cycle_output_mode_and_autosave` — `/settings`, `press("right")`, значение изменилось, `tui.json` обновлён, `Esc` закрывает.
10. `test_settings_cycle_theme` — фокус на теме, `press("right")`, тема изменилась и сохранилась.
11. `test_settings_escape_keeps_changes` — изменение + `Esc` → значение сохранено.

Обновить:

- `test_settings_modal_data_mode_clears_explicit_charts` — убрать `#settings-save`, использовать `pilot.press("left"/"right")`; проверки `app.settings.output_mode`, карточки, `_forced_charts` сохранить.
- `test_tab_completion_selects_experiment_and_params_show`, `test_params_modal_validation_visibility_and_save` — не трогать (не должны сломаться).
- `test_chat_picker_rename_new_and_delete_keys` — должен остаться зелёным.
- `test_chats_create_switch_rename_and_persist` — проверить, что не зависит от блокировки.

Регрессия (не менять): `test_demo_run_renders_card_summary_and_output_modes`, `test_stop_and_ctrl_c_cancel_active_run`, `test_search_enter_and_navigation`, `test_history_open_clone_and_persisted_output_mode`, `test_data_mode_hides_charts_even_from_old_persisted_flags`, `test_80x24_layout_keeps_composer_and_status_visible`, `test_question_mark_opens_help_when_composer_empty`, `test_ctrl_c_ladder_warns_then_exits`, `test_doctor_reports_an_unavailable_catalog`.

---

## 7. Документация

- `src/backend/README.md`:
  - таблица клавиш: `←` (пустой composer), `←/→` в настройках;
  - команды: `/settings` (строчный экран, автосейв), `/stop [id]`, `/theme`;
  - раздел про очередь: «прогоны исполняются по одному, очередь сохраняется, переключение чатов не блокируется».
- `tui/widgets/help_modal.py`: `KEY_ROWS`.
- `tui/design/text.py`: `hint_line()`.
- `plans/tui_redesign.md`: добавить запись в §0/§5 о `←` и очереди, сослаться на этот документ.

---

## 8. Что намеренно не делаем

- Параллельное исполнение нескольких прогонов.
- Отдельный worker-процесс и продолжение работы после закрытия TUI.
- Переименование экспериментов, `Chat.experiment_aliases`.
- `ExperimentManager`, двухколоночный экран, боковая колонка.
- Правку каталога `EXPERIMENTS`.
- Мышь как обязательный способ (клик по строкам новых экранов — опционально, не в v1).
- Автосохранение `/params` (форма с валидацией остаётся с явным «Сохранить»).
- Изменение API-контракта `GET /api/runs/active` (остаётся один исполняющийся).

---

## 9. Риски и подводные камни

1. **`recover()` и `ACTIVE_STATUSES`.** `queued` входит в активные статусы; без правки очередь умрёт при рестарте. Это первое, что нужно сделать в фазе 1.
2. **`_owned_by_live_process()`.** Для своего pid возвращает `run.id == self._active_id`; при очереди это ок только для активного. Для `queued` до этой ветки не доходить.
3. **Токен.** Не писать в `run.json`. Для переживших рестарт `queued` в live-режиме нужен `token_provider`; без токена — `ERROR` с понятным текстом, а не падение.
4. **`advance()` из потока `_execute`.** Вызывать после выхода из `with self._lock`, иначе возможен дедлок/рекурсия. Оборачивать в `try/except` + `logger.exception`.
5. **Стоимость опроса.** Не читать все прогоны каждые 0.3 с из Postgres; опрашивать только `watched` (5–10 id на чат). Для файлового store это дёшево, для Postgres — тоже, но не превращать в `list(limit=None)`.
6. **`check_action` и прямой вызов.** Гейт работает только при диспетчеризации через биндинг. Не вызывать `action_open_sessions` напрямую из `Composer._on_key` — гейт будет проигнорирован.
7. **`Input` и `left`.** Без `priority=True` биндинг приложения не сработает; с `priority=True` и корректным `check_action` — каретка сохраняется. Проверить тестом `test_left_with_text_moves_caret`.
8. **Тема.** Не циклить по `theme_choices()`: `dark`/`textual-dark` — одна тема. Использовать `THEME_CHOICES` + текущую, дедуплицировать по `normalize_theme`.
9. **Async-применение настроек.** `_set_output_mode`/`_apply_theme` шлют сообщения и трогают карточки; экран должен вызывать синхронные `*_now`, иначе понадобятся воркеры и появятся гонки.
10. **80×24.** Экран сессий и настройки не должны выдавливать composer/статус в маленьком терминале; `max-height` + прокрутка.
11. **Импорт `SettingsScreen` в тестах.** Не переименовывать модуль/класс; иначе `tests/test_tui_app.py` не импортируется целиком.
12. **API 409.** Второй прогон больше не 409; проверить, что клиенты/тесты не полагаются на старое поведение.
13. **`RunCard` для queued.** `started_at=None` → длительность «—»; это ожидаемо. Не показывать фазовый прогресс для queued.
14. **Справедливость очереди.** FIFO: три прогона из чата A задержат прогон из B. Для v1 приемлемо; задокументировать. Round-robin — позже.
15. **Рост очереди.** Опционально ограничить (например, 20) и отклонять с сообщением.

---

## 10. Definition of done

- `cd src/backend && uv run pytest` — зелёный, без новых пропусков.
- `←` на пустом composer открывает экран сессий; с текстом — двигает каретку; при модалке/палитре — не открывает.
- Переключение и создание чата во время прогона не блокируются; прогон продолжается; карточка обновляется в своём чате; при завершении в другом чате появляется уведомление.
- Два `/run` в одном чате: первый исполняется, второй `queued`, затем стартует автоматически.
- `/stop` отменяет прогон текущего чата; `/stop <id>` — конкретный; чужой фоновый прогон не трогается.
- Экран сессий показывает `running`/`queued`/`idle` и обновляется в реальном времени.
- Настройки: `↑/↓` — строки, `←/→` — значения, изменение сразу в `tui.json`, `Esc` закрывает; тема — строка, дефолт `dark`.
- README, `KEY_ROWS`, `hint_line` обновлены.
- Ручной smoke в `--demo`: две сессии, два прогона, переключение, экран сессий, настройки.

---

## 11. Порядок и оценка

| Фаза | Содержание | Оценка |
|---|---|---|
| 0 | `←` + hint/help/README | 1–2 ч |
| 1 | Очередь в сервисе, `chat_id`, `recover`, API | 1–1,5 дня |
| 2 | Переключение чатов, фоновые прогоны, `/stop` | 1 день |
| 3 | Экран сессий | 0,5–1 день |
| 4 | Настройки в стиле dsh-TUI | 0,5–1 день |
| 5 | Документация, ASCII, полировка | 0,5 дня |
| 6 | Авто-возврат прерванного (опционально) | 2–3 ч |

Итого: **3,5–5 дней** без фазы 6.
