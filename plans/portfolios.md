# План: «Мои портфели» для tinvest

Документ для агента-реализатора. База: commit `1e09d8a0`, ветка `feat/clickhouse-integration`.

**Соглашение о путях:** код — относительно `src/backend/`, тесты — `src/backend/tests/`, этот документ — `plans/portfolios.md`. Все команды запускаются из `src/backend/`.

---

## 0. Что изменилось после ревью (читать первым)

| Пункт | Решение |
|---|---|
| **P0-1. Малый портфель** | Строгие пороги по числу имён больше **не блокируют** эксперимент. Эксперименты идут на том, что есть, а в лог пишется `WARNING` (в TUI — жёлтым), что эксперимент рассчитан на выборку большего размера и результаты могут быть менее надёжными. Тот же текст попадает в `result["message"]` и показывается в карточке прогона. Причина берётся из исходных планов (`plans/task_3.md`, `task_4.md`, `task_5.md`). |
| **P0-2. `universe.parquet`** | Аналитика больше не читает общий файл с диска «на удачу». `load_panel` получает каталог явно, `distribution` получает каталог сэмпла через временный parquet. Кросс-процессная гонка (P1-5) не решается, но перестаёт портить результаты внутри одного процесса и при кэше. |
| **P1-3. Слои** | Принято: домен не знает про `Chat` и TUI. `PortfolioController.active(portfolio_id: str \| None)`. `ensure_default()` вызывается явно на старте приложения, а не в конструкторе. |
| **P1-4. Пустой портфель** | Принято: пустой портфель и пустой кортеж тикеров **запрещены везде**. Режима «весь рынок» через `tickers=()` нет. `DEFAULT_PORTFOLIO_TICKERS` — единственный дефолт. `max_names` удаляется полностью: он больше ничего не ограничивает. |
| **P1-5. TUI + API одновременно** | В этой итерации не трогаем. Остаётся известным ограничением: разные портфели в двух процессах пишут один `universe.parquet`. Фиксируем в docstring, отдельная задача позже. |

---

## 1. Ключевые решения

| # | Вопрос | Решение | Обоснование |
|---|--------|---------|-------------|
| 1 | Где хранить портфели | Файлы `<state_dir>/portfolios/<id>.json`, по файлу на портфель, рядом с `chats/` и `tui.json` | Требование «TUI не требует сети/токена для просмотра и редактирования». Аналогия с `ChatStore`: atomic write, устойчивость к порче. PostgreSQL не нужен: портфели — локальный контекст, как чаты |
| 2 | Редактируемость default | Default защищён полностью: нельзя удалить, переименовать, менять состав. Self-heal: при отсутствии/повреждении/изменении файла канонический пересоздаётся | Бизнес-правило «состав ровно 15 тикеров, отсутствие недопустимо». Другой набор — новый портфель |
| 3 | Область выбора | На чат (`Chat.portfolio_id`), fallback на default | Чат уже носитель контекста (`experiment_id`, `sample`, `params`); `/clone` и история работают единообразно |
| 4 | Портфель заменяет universe | Да: карточки API фильтруются по тикерам портфеля, `max_names`/`over_cap` больше нет | Кастомный портфель из неликвидных тикеров иначе не попадал бы в top-80 по обороту |
| 5 | Тикеры без свечей / вне каталога | Пропуск с предупреждением, не ошибка прогона. `sample_meta.missing_tickers` + `message` прогона | «One ticker must not stop the sweep». Ошибка — только если данных нет ни по одному тикеру |
| 6 | Пустой портфель, лимиты, дубликаты | Пустой запрещён (min 1). Кап 500. Дедуп с сохранением порядка, upper/strip. Формат `^[A-Z0-9][A-Z0-9.\-]{0,15}$`. Проверка существования тикера в API при сохранении не делается (offline-редактирование) | Пустая панель роняет всех аналитиков. Кап синхронизирован с прежним `max_names.max` |
| 7 | HTTP API / веб | CRUD — только TUI. Runner принимает `portfolio` в `sample`; нет ключа → default. API-эндпоинты можно добавить позже | «Всё должно работать через TUI»; домен не зависит от TUI |
| 8 | Demo-режим | Портфель отражается в `sample_meta` и в `summary.n_tickers` (синтетика подстраивается под N). Синтетические графики не меняются | Дешёво и консистентно; не ломает `test_tui_render` |
| 9 | Фиксация в Run | `Run.sample["portfolio"] = {"id","name","tickers"}` — снимок на момент запуска. `Run.sample_meta` — фактический состав + missing/excluded | Смена/удаление портфеля не меняет сохранённую историю, прогон воспроизводим |
| 10 | update vs редактирование | `update` = изменение состава (`add`/`remove`/форма), `редактирование` = имя + состав | Оба сценария покрыты |

---

## 2. Изменения поведения, о которых надо сказать пользователю

1. **При первом запуске создаётся `default` из 15 тикеров.** Все прогоны без явного выбора идут по нему.
2. **Режим «весь рынок» удалён.** `ResearchConfig.tickers` всегда непустой. `python -m tinvest.research` теперь собирает выборку по дефолтному портфелю (15 имён), а не top-80 по обороту.
3. **`TINVEST_RESEARCH_MAX_NAMES` больше не читается.** Поле `max_names` удаляется из `SAMPLE_FIELDS`, `SampleKey`, `ResearchConfig`, `select_included`, `EXCLUDE_OVER_CAP`, README и `.env.example`. Старые `run.json` с `max_names` не переписываются.
4. **Малый портфель не блокирует эксперименты.** Вместо пропуска — жёлтое предупреждение в логе, тот же текст в `result["message"]`, то есть в карточке прогона; результаты менее доверительные.
5. **`/api/tickers`, TUI-подсказки тикеров и `import_parquet` читают последний собранный `universe.parquet`**, то есть каталог последнего сэмпла, а не «весь рынок». `research __main__` собирает каталог сам, поэтому его это не касается. Это осознанное следствие режима портфелей; см. §12.

---

## 3. Архитектура

### 3.1 Слои

```
portfolios/   — домен: модели, файловый store, правила CRUD. Не импортирует Textual и Chat.
execution/    — резолв портфеля из sample, SampleKey, сборка bundle, sample_meta.
research/     — фильтрация каталога по тикерам, панель.
analytics/    — без изменений логики, кроме P0-1 (предупреждения вместо блокировки).
tui/          — Chat.portfolio_id, команды, пикер, форма, статус, цветной лог.
```

Правило: `portfolios/*` не импортирует `tinvest.tui.*`; `research/*` импортирует только `portfolios.models` (константы и валидация).

### 3.2 Новые файлы

```
src/backend/tinvest/portfolios/__init__.py      # реэкспорт models/store/controller
src/backend/tinvest/portfolios/models.py        # Portfolio, DEFAULT_*, normalize/validate, portfolio_from_sample, materialize
src/backend/tinvest/portfolios/store.py         # PortfolioStore (file-backed, ensure_default)
src/backend/tinvest/portfolios/controller.py    # PortfolioController (CRUD-правила, без Textual и Chat)
src/backend/tinvest/analytics/reliability.py    # warn_small_cross_section (P0-1)
src/backend/tinvest/tui/widgets/portfolio_picker.py
src/backend/tinvest/tui/widgets/portfolio_form.py
```

### 3.3 Поток данных

```
TUI: chat.portfolio_id
      │  controller.active(chat.portfolio_id)
      ▼
Portfolio ── materialize() ──► sample["portfolio"] = {"id","name","tickers"}
      │
      ▼
RunService.start(sample=...)
      │  Run.sample сохраняется как снимок
      ▼
execution.runner._execute:
    portfolio = portfolio_from_sample(sample)          # нет ключа → default
    key = SampleKey(..., tickers=tuple(sorted(portfolio["tickers"])))
    bundle = sample_cache.get_or_build(token, key)     # LRU на 3 ключа
      │
      ▼
    build_universe: shares API → card filter → оставить только tickers
                    → свечи (reuse parquet по тикеру)
                    → select_included(min_bars) → universe.parquet
    load_panel(root, return_jump=..., universe=universe)   # P0-2: каталог явно
    equal_weight_market(panel)
      │
      ▼
    on_sample(bundle) → ClickHouse publish (content-id сам различит состав)
      │
      ▼
    аналитики: работают на panel/market; distribution получает каталог сэмпла
      │
      ▼
    result.sample_meta += portfolio / missing_tickers / excluded
```

### 3.4 P0-1: предупреждения вместо блокировок

Три кросс-секционных порога перестают быть запретом:

| Эксперимент | Порог | Что меняется |
|---|---|---|
| `correlation` | `min_names_in_window=20` | окно считается на фактическом числе имён (минимум 2), `pair_corr` не остаётся весь NaN |
| `hypotheses` | `min_tickers=15` | поправка Холма и доля отклонений считаются на фактическом числе имён |
| `vol_forecast` | `min_tickers=40` | проверка `n_tickers` уходит из блокирующего гейта; остальные 5 проверок остаются |

Порог остаётся в конфиге как **рекомендуемый минимум** и триггер предупреждения. Если пользователь уменьшил порог в форме, предупреждения нет.

Предупреждение живёт в двух местах: `logger.warning` (жёлтая строка в `/log`) и `result["message"]` (карточка прогона; `run_card.py` уже рендерит `message` жёлтым).

---

## 4. Домен

### 4.1 `portfolios/models.py`

```python
DEFAULT_PORTFOLIO_ID: Final = "default"
DEFAULT_PORTFOLIO_NAME: Final = "default"
DEFAULT_PORTFOLIO_TICKERS: Final = (
    "SBER", "LKOH", "GAZP", "VTBR", "T", "YDEX", "X5", "ROSN",
    "NVTK", "GMKN", "PLZL", "TATN", "MOEX", "CHMF", "MTSS",
)  # ровно 15, порядок как в требовании
MAX_PORTFOLIO_TICKERS: Final = 500
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,15}$")

def normalize_tickers(raw: Iterable[str]) -> tuple[str, ...]:
    """strip → upper → отбросить пустые → дедуп с сохранением порядка."""

def validate_tickers(tickers: tuple[str, ...]) -> None:
    """ValueError: пусто / >500 / невалидный формат. Пустой кортеж запрещён."""

def validate_name(name: str) -> str:
    """strip, непустое, ≤64; иначе ValueError."""

@dataclass
class Portfolio:
    id: str
    name: str
    tickers: tuple[str, ...]
    created_at: datetime
    updated_at: datetime

    @property
    def is_default(self) -> bool: ...
    def to_dict(self) -> dict: ...      # schema_version=1, iso-даты (runs.models.iso)
    @classmethod
    def from_dict(cls, data) -> "Portfolio": ...  # нормализует tickers, валидирует

def default_portfolio() -> Portfolio: ...
def materialize(portfolio: Portfolio) -> dict[str, Any]:
    """{"id","name","tickers": list(...)} — снимок для sample."""

def portfolio_from_sample(sample: Mapping[str, Any]) -> dict[str, Any]:
    """Резолв sample["portfolio"] по правилам §5.1. Живёт здесь, чтобы demo не тянул runner."""
```

`portfolio_from_sample`:
- `sample.get("portfolio") is None` → `materialize(default_portfolio())`;
- не `Mapping` → `ValueError`;
- `tickers = normalize_tickers(raw.get("tickers") or ())`, затем `validate_tickers(tickers)` (пустой → `ValueError`);
- `id`/`name` по умолчанию `"custom"`; `tickers` — `list`.

Файл `state/portfolios/default.json`:

```json
{
  "schema_version": 1,
  "id": "default",
  "name": "default",
  "tickers": ["SBER","LKOH","GAZP","VTBR","T","YDEX","X5","ROSN","NVTK","GMKN","PLZL","TATN","MOEX","CHMF","MTSS"],
  "created_at": "2026-12-12T07:00:00+00:00",
  "updated_at": "2026-12-12T07:00:00+00:00"
}
```

### 4.2 `portfolios/store.py`

```python
class PortfolioStore:
    def __init__(self, root: Path | str): ...   # mkdir(parents=True, exist_ok=True); OSError → warning, не падать
    def ensure_default(self) -> Portfolio:
        """Нет файла / не читается / id/name/tickers не канон → перезаписать канон.
        OSError записи (read-only state dir) → warning, вернуть канон в памяти, не падать."""
    def list(self) -> list[Portfolio]           # default ПЕРВЫМ, остальные по updated_at desc; порча → skip+warning
    def load(self, portfolio_id: str) -> Portfolio | None
    def save(self, portfolio: Portfolio) -> None   # atomic_write_json
    def delete(self, portfolio_id: str) -> bool
    def find_by_name(self, name: str) -> Portfolio | None  # case-insensitive
```

Переиспользовать `tinvest.common.jsonio.atomic_write_json/read_json` и `_safe_path`-паттерн из `ChatStore` (`tui/chats.py:120-122`). Никаких новых env-переменных: каталог выводится из `state_dir`, который уже переезжает за `--runs-dir` (`tui/cli.py:49-50`).

### 4.3 `portfolios/controller.py`

Никакого `Chat` и Textual. Кэш `list()` инвалидируется на мутациях.

```python
class PortfolioController:
    def __init__(self, store: PortfolioStore): ...
    def ensure_default(self) -> Portfolio: ...          # вызывается явно из app
    def list(self) -> list[Portfolio]: ...             # кэш
    def get(self, portfolio_id: str) -> Portfolio | None: ...
    def find(self, text: str) -> Portfolio | None: ... # имя (case-insens.) или id
    def active(self, portfolio_id: str | None) -> Portfolio:
        """load(portfolio_id) или default; отсутствующий id → self-heal default."""
    def materialize(self, portfolio: Portfolio) -> dict: ...
    def create(self, name: str | None, tickers: Iterable[str]) -> Portfolio:
        """Пустое имя → portfolio-N; имя уникально case-insens.; валидация."""
    def rename(self, portfolio_id: str, name: str) -> bool:       # default → False
    def set_tickers(self, portfolio_id: str, tickers) -> bool:    # default → False; validate
    def update(self, portfolio_id: str, *, name: str, tickers: Iterable[str]) -> bool:
        """Атомарно: валидировать имя и состав, затем один save. default → False."""
    def add(self, portfolio_id: str, tickers) -> bool:            # union
    def remove(self, portfolio_id: str, tickers) -> bool:         # пусто → ValueError
    def delete(self, portfolio_id: str, *, active_id: str | None) -> bool:
        """default → False; pid == active_id → False; иначе store.delete."""
```

Правила:
- `create`: auto-имя `portfolio-N` (стиль `chat-N`); `validate_name`; `validate_tickers`; уникальность case-insensitive; имена из `RESERVED_PORTFOLIO_NAMES = ("show", "use", "new", "edit", "rename", "add", "remove")` запрещены.
- `rename`: default → `False`; пустое имя → `ValueError`; коллизия с **другим** портфелем → `ValueError`; совпадение с собственным именем (в любом регистре) — не ошибка; reserved-имена запрещены.
- `set_tickers`/`update`/`add`/`remove`: default → `False`; результат пуст → `ValueError("Портфель не может быть пустым")`; кап 500. `update` валидирует имя и состав **до** записи, чтобы не оставить частично применённое переименование.
- `delete`: удаление портфеля, используемого другим чатом, разрешено; тот чат при открытии уйдёт на default.
- Ошибки записи `OSError` логируются и превращаются в `False`/сообщение в ленту, UI не падает (как `ChatController._save`, `chats.py:277-281`).

---

## 5. Контракты данных

### 5.1 `portfolio` внутри `sample`

Портфель передаётся **материализованным**: execution не знает про store и `state_dir`.

```json
{
  "lookback_days": 1095,
  "min_bars": 252,
  "return_jump": 0.5,
  "refresh": false,
  "portfolio": {
    "id": "default",
    "name": "default",
    "tickers": ["SBER", "LKOH", "..."]
  }
}
```

Правила резолва (`portfolio_from_sample`):
- ключа нет / `None` → default-константа (старые чаты, API, `research __main__`);
- ключ есть, но не объект, пустые/невалидные тикеры → `ValueError` (граница должна чинить, не тихий fallback);
- тикеры нормализуются повторно (защита от API-мусора).

`max_names` в контракте отсутствует. Старые `Run.sample` с `max_names` не трогаются; runner незнакомые ключи игнорирует.

### 5.2 `Chat`

`tui/chats.py`: `portfolio_id: str | None = None` в dataclass, `to_dict`/`from_dict`. Старые файлы без поля → `None` → default. `ChatController` не меняется.

### 5.3 `Run.sample_meta`

```json
{
  "fingerprint": "sha256:…",
  "n_tickers": 14,
  "n_rows": 15330,
  "start": "…", "end": "…",
  "portfolio": {"id": "default", "name": "default", "tickers": ["…15…"]},
  "missing_tickers": ["X5"],
  "excluded": {"TATN": "too_few_bars"}
}
```

`portfolio` — запрошенный снимок; `missing_tickers` = запрошенные − присутствующие в панели; `excluded` — причины из `universe.exclude_reason` для запрошенных. `sample_meta(bundle)` (структурная) не меняется.

### 5.4 `SampleKey`

```python
@dataclass(frozen=True)
class SampleKey:
    lookback_days: int
    min_bars: int
    return_jump: float
    refresh: bool
    tickers: tuple[str, ...]   # обязательное, непустое
```

`max_names` удалён. Все конструкции — только именованные аргументы.

Инвентаризация (проверена по репозиторию):

| Файл | Стало |
|---|---|
| `execution/sample.py::cached_key` | 5 полей, включая `tickers` |
| `execution/runner.py::_execute` | `tickers=tuple(sorted(portfolio["tickers"]))` |
| `tests/conftest.py:109` | `SampleKey(lookback_days=0, min_bars=0, return_jump=0.5, refresh=False, tickers=("AAA","BBB","CCC"))` |
| `clickhouse/import_parquet.py:108` | `SampleKey(lookback_days=0, min_bars=0, return_jump=args.return_jump, refresh=False, tickers=DEFAULT_PORTFOLIO_TICKERS)` |
| `tests/test_clickhouse_identity.py:96` | именованные, `tickers=("AAA",)` |

`SampleCache` — LRU на 3 записи:

```python
self._bundles: OrderedDict[SampleKey, SampleBundle]
# hit → move_to_end; insert → evict oldest; refresh=True всегда пересобирает.
# cached_key сохраняет refresh=False, как сейчас.
# лог строительства: n_tickers=len(key.tickers)
```

### 5.5 `ResearchConfig`

```python
@dataclass(frozen=True)
class ResearchConfig:
    lookback_days: int = 1095
    min_bars: int = 252
    return_jump: float = 0.5
    refresh: bool = False
    tickers: tuple[str, ...] = DEFAULT_PORTFOLIO_TICKERS
    output: Path = field(default_factory=default_output_dir)
    compare_ticker: str | None = None

    def __post_init__(self) -> None:
        tickers = normalize_tickers(self.tickers)
        validate_tickers(tickers)          # пустой кортеж → ValueError
        object.__setattr__(self, "tickers", tickers)
        ...
```

`max_names` удалён. `load_research_settings` больше не читает `TINVEST_RESEARCH_MAX_NAMES`.

### 5.6 Контракт предупреждения (P0-1)

Единый помощник `tinvest/analytics/reliability.py`:

```python
def warn_small_cross_section(
    *, experiment: str, n_names: int, required: int, reason: str,
) -> str | None:
    """WARNING в лог + возврат текста (None, если порог соблюдён). Не бросает."""
```

Текст (ровно один формат):

```
Эксперимент «{experiment}» рассчитан на портфель не меньше {required} имён: {reason}.
Сейчас в портфеле {n} имён; прогон продолжается, результаты могут быть менее надёжными.
```

Причины:
- `correlation`: «средняя парная корреляция — кросс-секционная величина: на малом числе имён среднее по окну и сравнение режимов с рыночной волатильностью неустойчивы»;
- `hypotheses`: «доля отклонений после поправки Холма считается по семейству тикеров: на малом числе имён доля неустойчива»;
- `vol_forecast`: «модель прогноза обучается и проверяется на кросс-секции: на малом числе тикеров ROC-AUC и сравнение с `rv_21` шумные».

Каждый аналитик сохраняет возвращённый текст в `self.reliability_note`; `_run_*` в `runner.py` кладёт его в `result["message"]` (см. §6.5).

---

## 6. Research / execution: изменения по файлам

### 6.1 `research/config.py`

- Добавить `tickers` с дефолтом `DEFAULT_PORTFOLIO_TICKERS`, нормализация и `validate_tickers` в `__post_init__`.
- Удалить `max_names` и его проверку.
- `load_research_settings`: удалить чтение `TINVEST_RESEARCH_MAX_NAMES`.

### 6.2 `research/universe.py`

- Удалить `EXCLUDE_OVER_CAP`.
- `select_included(evaluations, *, min_bars)` — без `max_names`; все прошедшие проверки получают `""`, остальные — `too_few_bars`/`zero_turnover`.
- `build_universe`: после `passes_card_filter` отфильтровать карточки:

```python
wanted = set(settings.tickers)
cards = [c for c in cards if str(c["ticker"]) in wanted]
missing = sorted(wanted - {str(c["ticker"]) for c in cards})
if missing:
    logger.warning("Тикеры портфеля отсутствуют в каталоге: %s", ", ".join(missing))
...
selection = select_included(evaluations, min_bars=settings.min_bars)
```

- Свечи: без изменений, per-ticker reuse; качаются только тикеры портфеля.
- `universe.parquet` = каталог портфеля; `included` = прошедшие проверки. `included_tickers()`/`/api/tickers`/`ticker_options` меняются автоматически (см. §2.5).
- В docstring `build_universe` зафиксировать: файл общий на процесс/проект, последний сборщик побеждает; одновременные прогоны разных портфелей из TUI и API не поддерживаются (P1-5).
- `fetch_errors.csv` — без изменений.

### 6.3 `research/panel.py` — P0-2

```python
def load_panel(
    root: Path | str | None = None,
    *,
    return_jump: float = 0.5,
    universe: UniverseFrame | None = None,
) -> PanelFrame:
    base = Path(root) if root is not None else project_root()
    catalog = universe if universe is not None else read_universe(base)
    ...
```

Аргумент опциональный: `research/__main__.py` и `import_parquet` продолжают читать файл; тесты не меняются.

### 6.4 `execution/sample.py`

- `SampleKey` по §5.4.
- `SampleCache`: LRU на 3, `OrderedDict`, lock как сейчас.
- `get_or_build`: `ResearchConfig(..., tickers=key.tickers)`; `load_panel(root, return_jump=key.return_jump, universe=universe)` — **обязательно передать только что собранный каталог**.
- `cached_key` сохраняет `refresh=False`.
- Лог: `lookback`, `min_bars`, `n_tickers`, `refresh`.

### 6.5 `execution/runner.py`

```python
portfolio = portfolio_from_sample(sample)
key = SampleKey(
    lookback_days=int(sample.get("lookback_days", 1095)),
    min_bars=int(sample.get("min_bars", 252)),
    return_jump=float(sample.get("return_jump", 0.5)),
    refresh=bool(sample.get("refresh", False)),
    tickers=tuple(sorted(portfolio["tickers"])),
)
bundle = sample_cache.get_or_build(token, key)
if bundle.panel.empty:
    raise ValueError(f"Портфель «{portfolio['name']}»: нет данных ни по одному тикеру")
...
meta = result.setdefault("sample_meta", sample_meta(bundle))
meta["portfolio"] = portfolio
actual = set(pd.DataFrame(bundle.panel)["ticker"].astype(str))
requested = set(portfolio["tickers"])
meta["missing_tickers"] = sorted(requested - actual)
universe = pd.DataFrame(bundle.universe)
meta["excluded"] = {
    str(row.ticker): str(row.exclude_reason)
    for row in universe.loc[(~universe["included"]) & universe["ticker"].isin(requested)].itertuples()
}
if meta["missing_tickers"]:
    note = f"Тикеры портфеля без данных: {', '.join(meta['missing_tickers'])}."
    result["message"] = f"{result['message']} {note}" if result.get("message") else note
```

`sample_meta(bundle)` не меняется. `RunService`, stores, ClickHouse-публикация — ноль изменений.

Предупреждение в карточку: `_run_correlation` и `_run_hypotheses` возвращают `"message": analysis.reliability_note`; `_run_vol_forecast` сохраняет свою логику message и добавляет note:

```python
note = analysis.reliability_note
if note:
    message = f"{message} {note}" if message else note
```

### 6.6 `analytics/distribution.py` и `_run_distribution` — P0-2

`_run_distribution` уже создаёт `TemporaryDirectory` для фигур. Туда же положить каталог сэмпла:

```python
universe_file = Path(tmp) / "universe.parquet"
bundle.universe.to_parquet(universe_file, index=False)
analysis = ReturnDistribution(DistributionConfig(
    figures_dir=figures,
    universe_path=universe_file,
))
```

Аналитика `distribution.py` не меняется. После этого её метрики всегда считаются по каталогу своего сэмпла, а не по последнему файлу на диске.

### 6.7 `catalog.py`, `tui/params.py`

- `SAMPLE_FIELDS`: удалить `max_names`.
- У полей `min_tickers` (hypotheses/vol_forecast) и `min_names_in_window` (correlation) заменить подпись на «Рекомендуемый минимум …» — теперь это триггер предупреждения, а не запрет.
- `params_table_rows(experiment_id, sample, params, *, portfolio: str)` — первой строкой `["portfolio", f"{name} ({n} тикеров)"]`.
- `sample_defaults()` автоматически без `max_names`.

### 6.8 `tui/demo.py`

- Резолв: `portfolio = portfolio_from_sample(sample or {})` из `portfolios.models` (не из runner).
- `n = len(portfolio["tickers"])`.
- `_payload(experiment)` не менять, но после получения payload:
  - если `payload["summary"]` — dict и содержит `n_tickers`, переписать на `n`;
  - `payload["sample_meta"] = {"fingerprint": "sha256:demo", "n_tickers": n, "n_rows": n * 720, "start": ..., "end": ..., "portfolio": portfolio}`.
- QQ-панели `_distribution` — опционально по первым 4 тикерам; не обязательный пункт.

### 6.9 `clickhouse/import_parquet.py`

- `SampleKey(...)` именованными аргументами, `tickers=DEFAULT_PORTFOLIO_TICKERS`.
- Помнить: инструмент читает последний `universe.parquet`/панель с диска; отдельный `--portfolio` вне scope.

### 6.10 Документация

- `README.md`: убрать строку `TINVEST_RESEARCH_MAX_NAMES`; добавить раздел о портфелях: где лежат, как создать, что прогон по умолчанию идёт по `default` (15), что при малом портфеле эксперименты идут с предупреждением.
- `src/backend/.env.example`: убрать `TINVEST_RESEARCH_MAX_NAMES`.
- `plans/task_5.md` §3: 5 блокирующих проверок + предупреждение о `n_tickers` (6-я строка больше не блокирует). `plans/task_3.md`/`task_4.md` — добавить по одному предложению о предупреждении при малом числе имён. `plans/task_1.md` — пометить `max_names`/`over_cap` как исторический этап, который в режиме портфелей не применяется.

---

## 7. Аналитика: P0-1 детально

### 7.1 `analytics/reliability.py`

Новый модуль; `logging.getLogger(__name__)`, уровень WARNING, без исключений. Импортируется тремя аналитиками. Каждый аналитик инициализирует `self.reliability_note = None` в `__init__` и присваивает результат helper'а; при отсутствии предупреждения остаётся `None`.

### 7.2 `analytics/correlation.py`

В `analyze`, после `wide, meta = _wide_returns(panel)`:

```python
n_names = int(wide.shape[1])
effective = max(2, min(self.config.min_names_in_window, n_names))
self.reliability_note = warn_small_cross_section(
    experiment="Корреляции",
    n_names=n_names,
    required=self.config.min_names_in_window,
    reason="средняя парная корреляция — кросс-секционная величина: ...",
)
...
rolling = _rolling_windows(wide, market, window=..., min_names=effective, ...)
```

`min_names_in_window` остаётся в `CorrelationConfig` и форме. При `n_names >= required` поведение прежнее, `reliability_note is None`.

### 7.3 `analytics/hypotheses.py`

В `analyze`:

```python
n_names = len(self._series)          # тикеры с рядом
self._effective_min_tickers = max(1, min(self.config.min_tickers, n_names))
self.reliability_note = warn_small_cross_section(experiment="Гипотезы", n_names=n_names, required=self.config.min_tickers, reason="...")
_apply_holm_families(..., min_tickers=self._effective_min_tickers, ...)
_build_summaries(..., min_tickers=self._effective_min_tickers, ...)
```

`self._effective_min_tickers` использовать также в `chart_specs` и `plot` (инициализировать в `__init__`/`prepare` значением конфига), чтобы график и таблицы не расходились.

### 7.4 `analytics/vol_forecast.py`

В `analyze` (до `_evaluate_gate`), по панели:

```python
n_tickers = int(pd.DataFrame(self._panel)["ticker"].nunique())
self.reliability_note = warn_small_cross_section(
    experiment="Прогноз волатильности",
    n_names=n_tickers,
    required=self.config.min_tickers,
    reason="модель прогноза обучается и проверяется на кросс-секции: ...",
)
gate_df, gate_passed, gate_values = _evaluate_gate(...)
```

В `_evaluate_gate` проверка `n_tickers` убирается из `checks`; предупреждения там больше нет.

```python
checks = [
    # n_tickers убран из checks
    ("n_market_days", ...),
    ("null_return_share", ...),
    ("median_labels", ...),
    ("n_test_dates", ...),
    ("both_classes", ...),
]
```

`gate_values["n_tickers"]` остаётся, `VolForecastSummary.n_tickers` остаётся. `task5_gate.csv` теперь содержит 5 строк; `task5_skipped.txt` — только реально заблокировавшие проверки. Документацию обновить (§6.10).

### 7.5 TUI: жёлтый WARNING в логе

Сейчас `_LogHandler` (`tui/app.py:100-115`) отдаёт в `write_log` только текст, а `LogScreen` пишет строки без стиля (`tui/widgets/log_modal.py:42-50`). Изменить:

```python
# tui/widgets/log_modal.py
@dataclass(frozen=True)
class LogLine:
    level: int
    text: str

# on_mount
for line in self.lines:
    if isinstance(line, LogLine):
        style = "red" if line.level >= logging.ERROR else ("yellow" if line.level >= logging.WARNING else "")
        log.write(Text(line.text, style=style) if style else line.text)
    else:
        log.write(line)
```

```python
# tui/app.py
self._log_lines: deque[LogLine] = deque(maxlen=2000)

def write_log(self, message: str, *, level: int = logging.INFO) -> None:
    stamp = time.strftime("%H:%M:%S")
    self._log_lines.append(LogLine(level=level, text=f"{stamp}  {message}"))

# _LogHandler.emit
self.app.write_log(message, level=record.levelno)
```

Прямые вызовы `write_log("...")` (например, ошибка восстановления истории, `app.py:232`) продолжают работать: уровень INFO. Предупреждения аналитиков попадают в `/log` жёлтым автоматически, потому что их логгеры входят в `tinvest`.

### 7.6 Тесты P0-1

- `test_reliability.py`: helper пишет WARNING только при `n < required`; текст содержит «менее надёжными»; при `n >= required` — тишина.
- `test_analytics_small_sample.py`:
  - correlation: 15 имён, дефолт 20 → warning в `caplog`, `analysis.reliability_note` непустой, `pair_corr` не весь NaN, `n_names == 15`; 25 имён → без warning и `reliability_note is None`.
  - hypotheses: 14 имён, дефолт 15 → warning, `reliability_note` непустой, сводка непустая; 15 → без warning.
  - vol_forecast: 15 тикеров, 520 дней → warning, `gate_passed is True` (если остальные 5 проверок проходят), метрики непустые, `task5_skipped.txt` отсутствует. Если тест выходит тяжёлым, допустимо оставить один такой прогон — существующий тест на 40×520 уже тренирует модели.
  - runner-уровень: `result["message"]` содержит текст предупреждения для correlation/hypotheses/vol_forecast (monkeypatch панели/аналитики).

---

## 8. TUI

### 8.1 Команды (`tui/commands/registry.py`)

Новая категория `portfolio`; `help_groups`: order `("experiment", "runs", "chat", "portfolio", "view", "system")`, label `"Портфели"`.

| Команда | Usage | Поведение |
|---|---|---|
| `/portfolios` | `/portfolios` | Модальный пикер (все действия) |
| `/portfolio` | `/portfolio [show\|use\|new\|edit\|rename\|add\|remove] …` | Без аргументов/`show` — таблица текущего портфеля |
| | `/portfolio <name>` | Быстрое переключение: сначала подкоманды, потом имя/id |
| | `/portfolio use <name>` | Явное переключение |
| | `/portfolio new [name] [TICKERS…]` | Создать; без тикеров → форма состава; пустое имя → `portfolio-N` |
| | `/portfolio edit [name]` | Форма «имя + состав» (default → сообщение «защищён») |
| | `/portfolio rename <name>` | Переименовать активный (default → отказ) |
| | `/portfolio add <T…>` / `remove <T…>` | Правки активного (default → отказ; remove до пустого → отказ) |

Удаление — только пикером, двойное `d`. Алиасов нет. Если имя портфеля совпадает с подкомандой, приоритет у подкоманды; такие имена `create`/`rename` отклоняют (`ValueError`).

### 8.2 Пикер `tui/widgets/portfolio_picker.py`

Клон `ChatPicker`:

```python
@dataclass(frozen=True)
class PortfolioAction:
    kind: str            # switch | new | rename | edit | delete
    portfolio_id: str | None = None
    name: str | None = None
    tickers: tuple[str, ...] | None = None

class PortfolioPicker(ModalScreen[PortfolioAction | None]):
    BINDINGS = [escape, n new, r rename, e edit, d delete]
```

- Строка: `● name · N тикеров · dd.mm HH:MM`; у default — `· защищён`.
- Превью тикеров выделенного портфеля (`OptionHighlighted`, wrap).
- `n` → Input имени (пусто = auto) → dismiss `new` → App открывает форму состава.
- `r` → Input имени (prefill) → dismiss `rename`.
- `e` → dismiss `edit` → App открывает форму.
- `d` → второе `d`; default/активный → hint-отказ.
- Подсказка: `Enter — выбрать · n — новый · r — имя · e — состав · d — удалить · Esc`.

### 8.3 Форма `tui/widgets/portfolio_form.py`

`PortfolioFormScreen(ModalScreen[tuple[str, tuple[str, ...]] | None])` по образцу `ParamFormScreen`:

- `Input` «Имя портфеля» (prefill; при создании пустое разрешено — тогда auto, при редактировании пустое → ошибка);
- `TextArea` «Тикеры»: разделители пробел/запятая/перенос; placeholder `SBER, LKOH, GAZP…`;
- live-превью нормализованного списка на `TextArea.Changed`;
- валидация `validate_name`/`normalize_tickers`/`validate_tickers`; ошибки в `#portfolio-error` стилем `✗ …`;
- кнопки Сохранить/Отмена, Esc, CSS как в `param_form`.

### 8.4 `tui/app.py`

- `__init__`: `self.portfolio_store = PortfolioStore(self.state_dir / "portfolios")`; `self.portfolios = PortfolioController(self.portfolio_store)`; **явно** `self.portfolios.ensure_default()` (P1-3). При ошибке записи — warning, приложение продолжает работать.
- `_bootstrap_chat`: если `chat.portfolio_id` пуст/не найден → `DEFAULT_PORTFOLIO_ID`; `chats.touch()`.
- `_start_run`: `portfolio = self.portfolios.active(chat.portfolio_id)`; `sample = {**chat.sample, "portfolio": self.portfolios.materialize(portfolio)}`. Это единственная точка подмешивания — `/run`, `/demo` и будущие запуски идут через неё.
- `cmd_portfolios`/`cmd_portfolio`: обработчики, dismiss-callback пикера/формы; форма `edit` применяет `controller.update(...)` (имя + состав одной записью), форма `new` — `controller.create(...)`; после switch — `chats.touch()`, сообщение `Портфель переключён на «X» (N тикеров). Следующие прогоны — по нему.`, `_update_status()`.
- `cmd_clone`: `raw = (run.sample or {}).get("portfolio") or {}`; если `raw.get("id")` найден в сторе — `chat.portfolio_id = id`, иначе default + warn. Из `chat.sample` **удалить** ключ `"portfolio"` (снимок живёт в `Run.sample`, не в контексте чата).
- `_update_status`: `portfolio=f"портфель: {active.name}"`.
- `_refresh_palette`: `portfolios=self.portfolios.list()`.
- `/status`, `/doctor`: активный портфель, число портфелей, default intact.

### 8.5 Статус, карточки, completion

- `tui/widgets/status_line.py`: `set_state(..., portfolio: str = "")`; порядок `chat · experiment · портфель: X · run… · output · theme`.
- `tui/widgets/run_card.py`: если `run.sample.get("portfolio")` — строка «Портфель: {name}» в шапке. Предупреждение из `run.message` уже рендерится (жёлтым); отдельных правок для него не нужно.
- `commands/completion.py::complete_line(..., portfolios=None, portfolio_tickers=None)`:
  - `/portfolio` → подкоманды;
  - `use|edit|rename` → имена портфелей;
  - `add|remove` → тикеры активного портфеля + `ticker_options` (последний собранный каталог);
  - `/portfolios` → пусто.

### 8.6 Лог

См. §7.5. WARNING — жёлтый, ERROR — красный; это единственное изменение визуала лога.

---

## 9. Edge cases

| Ситуация | Поведение |
|---|---|
| Тикер не прошёл `passes_card_filter` / отсутствует в API | Пропуск; `sample_meta.missing_tickers` + `message`; прогон продолжается |
| Все тикеры без данных | `ValueError` до аналитик, статус `error`, сообщение с именем портфеля |
| Портфель меньше рекомендуемого | Эксперимент идёт; WARNING в лог (жёлтый); результаты помечены как менее надёжные |
| Удаление портфеля, используемого другим чатом | Разрешено; тот чат при открытии уходит на default |
| Удаление/правка default | Запрещено контроллером + self-heal стора |
| Переименование | Старые `Run.sample.portfolio.name` — снимок, не меняются |
| Правка состава между прогонами | Новый `SampleKey.tickers` → новый bundle → новый ClickHouse `sample_id` |
| Удалённый портфель в старом чате | `/run` → default; `/clone` → предупреждение и default |
| Правка портфеля во время прогона | Разрешена: прогон использует снимок, следующий — новый состав |
| `--demo` | Работает offline; meta/summary отражают портфель |
| `--runs-dir` | Портфели переезжают вместе с чатами (`state_dir` = parent) |
| Дубликаты/регистр | upper + dedup; `TATN` и `TATNP` — разные |
| Read-only `state_dir` | default в памяти, warning в лог, UI не падает |
| Кросс-процессные прогоны разных портфелей | Не поддерживаются (P1-5); задокументировать |

---

## 10. Тест-план

### Новые файлы

1. **`tests/test_portfolios.py`**
   - normalize (upper/dedup/порядок/пустые), validate (пусто/501/формат), name (пусто/64/trim);
   - store CRUD, порядок default first, порча файла → skip, `find_by_name`;
   - self-heal: удалить файл / изменить состав / имя / id → `ensure_default` восстанавливает;
   - read-only: `atomic_write_json` бросает `OSError` → `ensure_default` не падает;
   - controller: `active(None)`/`active("deleted")` → default; materialize; create auto-name/уникальность/валидация; rename default → False; set_tickers default → False; `update` валидирует до записи; add/remove; remove до пустого → ValueError; delete default/active → False; delete другого → True; инвалидация кэша.
2. **`tests/test_execution_portfolio.py`**
   - runner без `portfolio` → `key.tickers == DEFAULT`; с портфелем → сортированный состав; пустые/битые tickers → ValueError;
   - `sample_meta.portfolio/missing_tickers/excluded`; пустая панель → ValueError с именем портфеля; message про missing;
   - `portfolio_from_sample` (default, id/name, невалидный);
   - SampleCache: два ключа → два bundle; повтор → reuse; 4-й ключ вытесняет 1-й; `refresh` → rebuild;
   - `load_panel` получает каталог, собранный в этом же `get_or_build` (monkeypatch-захват аргумента `universe`);
   - distribution: `_run_distribution` пишет каталог сэмпла во временный parquet и `DistributionConfig` указывает на него (monkeypatch `ReturnDistribution`).
3. **`tests/test_universe_portfolio.py`**
   - карточки фильтруются по tickers; свечи качаются только для портфельных (счётчик вызовов);
   - `select_included` без cap: все прошедшие включены, `over_cap` больше не появляется;
   - missing не роняет;
   - `ResearchConfig(tickers=())` → ValueError; невалидный формат → ValueError.
4. **`tests/test_analytics_small_sample.py`** — см. §7.6.
5. **`tests/test_tui_portfolios.py`**
   - boot: default создан (15 в файле), статус содержит `портфель: default`, `/portfolio` → таблица;
   - `/run` без настройки: fake runner захватывает `sample["portfolio"]["tickers"] == DEFAULT`;
   - `/portfolio new my SBER GAZP` → создание/переключение, следующий `/demo` использует новый состав, статус обновлён;
   - пикер: `n/r/e/d d`; `d` на default/активном → не удаляет;
   - persistence: перезапуск → `chat.portfolio_id` сохранён; удалённый портфель → fallback default;
   - `/clone` переносит портфель; удалённый → warn + default;
   - `/portfolio add/remove`, remove последнего → ошибка в ленте;
   - лог: `write_log(..., level=WARNING)` → `_log_lines[-1].level == WARNING`; helper рендера даёт `Text(style="yellow")`;
   - карточка прогона: `run.message` содержит предупреждение и рендерится жёлтым (fake runner возвращает `message`).

### Обновления существующих

- `tests/conftest.py`, `tests/test_clickhouse_identity.py` — `SampleKey` (§5.4).
- `tests/test_task1_panel.py` — удалить/переписать `test_max_names_keeps_top_turnover`; `select_included` без `max_names`.
- `tests/test_task5_forecast.py` — гейт: 5 строк, `n_tickers` не блокирует; `test_gate_skips_training` продолжает проходить за счёт 300 < 400 дней.
- `tests/test_tui_commands.py` — completion-ветки `portfolio`.
- `tests/test_tui_render.py` / `tests/test_tui_app.py` — demo sample `{}` → `meta.portfolio == default`.

### Регрессия

`test_task1_panel`, `test_chart_series`, `test_store_contract`, `test_runs_*`, `test_clickhouse_*` — без изменения логики.

---

## 11. Этапы реализации

**Этап 0. Инвентаризация.** `grep -rn "SampleKey\|max_names\|over_cap\|included_tickers\|min_tickers\|min_names_in_window" src/backend/`; прочитать `tui/widgets/run_card.py`, `tui/controllers/runs.py`, `common/jsonio.py`, frontend `types.ts`/`ParamForm.tsx`. Зафиксировать список точек.

**Этап 1. Домен.** `portfolios/{models,store,controller}.py` + `test_portfolios.py`. DoD: self-heal идемпотентен, default защищён.

**Этап 2. Research.** `ResearchConfig.tickers`, удаление `max_names`/`over_cap`, `select_included`, `build_universe`, `load_panel(universe=)` + `test_universe_portfolio.py`. DoD: legacy-тесты зелёные (кроме поправленных под новый контракт).

**Этап 3. Аналитика P0-1.** `reliability.py`, правки correlation/hypotheses/vol_forecast, цветной лог + `test_analytics_small_sample.py`. DoD: при 15 именах все три эксперимента доходят до результата, warning в caplog.

**Этап 4. Execution.** `SampleKey`, LRU, `portfolio_from_sample`, runner meta, demo, `_run_distribution` (P0-2) + `test_execution_portfolio.py`. DoD: весь pytest зелёный, кроме ещё не написанных TUI-тестов.

**Этап 5. TUI-ядро.** `Chat.portfolio_id`, registry+completion, picker, form, handlers, статус + `test_tui_portfolios.py`. DoD: acceptance-сценарии 1–5.

**Этап 6. Полировка и доки.** `/params`, RunCard, `/clone`, `/status`, `/doctor`, help, README, `.env.example`, `plans/task_*.md` (§6.10), frontend-проверка.

**Этап 7. Финал.** Полный `uv run pytest`; ручные сценарии `tinvest-tui --demo` и live: создание/правка/удаление/переключение, прогон до/после, проверка `run.json` снимка, предупреждение на малом портфеле.

---

## 12. Вне scope / риски / отвергнутые альтернативы

**Вне scope:**
- HTTP-эндпоинты CRUD портфелей и веб-UI (домен готов, добавим позже).
- Колонка `portfolio_id` в ClickHouse `sample_publications` (content-id уже различает составы).
- Per-portfolio каталоги `data/processed/<portfolio>/` и решение кросс-процессной гонки (P1-5 — отдельная задача).
- Флаг `--portfolio` для `research __main__`.
- Возврат режима «весь рынок»: удалён осознанно; если понадобится — отдельная явная команда/флаг, не пустой кортеж.

**Риски:**
1. `X5`/`T` могут не пройти card filter — покрыто missing-механикой; в текущем кэше все 15 проходят.
2. Удаление `max_names` — breaking для скриптов, читающих `TINVEST_RESEARCH_MAX_NAMES`; отражено в README.
3. `research __main__` теперь считает 15 имён вместо top-80 — ожидаемое следствие решения; сказать в README.
4. Большие портфели (500) — время fetch; кап синхронизирован с прежним `max_names.max`.
5. TUI и API одновременно с разными портфелями пишут один `universe.parquet`; аналитика уже не страдает (P0-2), но `/api/tickers`/`import_parquet`/`research __main__` видят последний каталог. Задокументировать.

**Отвергнуто:**
- хранение в `tui.json` (смешение настроек и данных);
- PostgreSQL-таблица (нарушает offline-constraint);
- портфель как фильтр поверх top-`max_names` (не заменяет выборку);
- глобальный выбор в настройках (рассинхрон с чатом и `/clone`);
- `portfolio_id` + store внутри execution (runner узнал бы state TUI);
- `tickers=()` как legacy-режим (пустой кортеж запрещён; дефолт всегда есть).

---

## 13. Acceptance

1. Свежий запуск создаёт `<state_dir>/portfolios/default.json` с ровно 15 тикерами; default защищён от удаления/переименования/правки состава.
2. Имя активного портфеля видно в статус-строке, `/portfolio` и `/params`.
3. `/run` без настройки идёт по default; смена портфеля в чате влияет на следующий прогон и не меняет историю.
4. CRUD полностью доступен из TUI; удаление — только пикером с двойным `d`; активный/default не удаляются.
5. Портфель из 15 имён: `distribution`, `volume`, `correlation`, `hypotheses`, `vol_forecast` доходят до результата; предупреждение о рекомендуемом размере для correlation/hypotheses/vol_forecast есть жёлтым в `/log` **и** в карточке прогона (`run.message`).
6. `Run.sample` содержит материализованный портфель; после удаления/правки портфеля старый прогон и `/clone` не ломаются.
7. `pytest` зелёный; `tinvest-tui --demo` и live-сценарии проходят.
