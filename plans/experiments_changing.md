# Архитектурный проект: настраиваемый период [start, end] + сохранение реальных графиков с кликабельной ссылкой

Документ для реализации. Все продуктовые развилки закрыты; места, требующие проверки по коду,
помечены `VERIFY` и подтверждены ниже по фактическому состоянию репозитория.

---

## 1. Решения по вопросам

| # | Вопрос | Решение | Обоснование |
|---|---|---|---|
| 1 | Дефолт начала периода | `start = end − MARKET_HISTORY_DAYS (730 календарных дней)`, скользящий; резолвится при постановке прогона в очередь | 730 календарных дней дают ~500 торговых баров: это выше дефолтного `min_bars=252` и нужно для гейта `vol_forecast` (`min_market_days=400`). Прежняя реализация читала **всю накопленную** историю; теперь по умолчанию читается окно 730 дней. Это осознанное изменение поведения: старая история остаётся в ClickHouse и доступна через `start_date` |
| 2 | Уровень полей периода | **Общие поля выборки**: `sample.start_date`, `sample.end_date` | Период меняет контент выборки → обязан быть в `SampleKey`; все 5 экспериментов `needs_sample=True`; один источник правды для TUI/API через `SAMPLE_FIELDS` |
| 3 | Что такое «реальные графики» | Только Matplotlib-PNG, которые рисует `Analysis.plot()` каждого эксперимента. **Никаких CSV, txt, meta.json и прочих файлов в папке результатов** — только PNG | Требование: пользователю нужны только графики. Метаданные прогона уже хранятся в `Run` (run.json/store), дублировать их в `results/` не нужно |
| 4 | Demo-режим | `demo_run_experiment` — отдельный синтетический runner, он не вызывает `_run_*`. Для него делаем полноценный fallback `ChartSpec → PNG` через новый `tinvest/charts/export.py`, поддерживающий **все 10 видов** ChartSpec | Demo использует все 10 видов (`histogram`, `qq_grid`, `boxplot`, `scatter`, `errorbar`, `heatmap`, `dual_line`, `bar`, `line`, `grouped_bar`). Сохранение работает и в demo |
| 5 | Ссылка на папку | В чат приходит **кликабельная ссылка на путь к папке с графиками**; клик по ней копирует путь в буфер обмена и показывает toast «Ссылка на папку скопирована». Никакого открытия папки/IDE/ФМ нет. Отдельной slash-команды **нет** (существующий `/open <id>` не трогаем: он вставляет сохранённый прогон в ленту) | Не конфликтуем с занятым `/open`. Копирование пути работает в любом терминале и не зависит от окружения/WSL/IDE |
| 6 | Что такое сессия | **Чат TUI** (`Chat.id` — якорь, имя — человекочитаемая часть папки). API-прогоны без чата → корзина `results/api/` | `Run.chat_id` уже существует; имя чата редактируемо, id стабилен |

Дополнительные зафиксированные решения:

- **Включительность `end`**: граница = конец московского дня `end` (`end+1 день 00:00 MSK − 1 мс` в UTC). Незавершённый сегодняшний бар отбрасывается `clean_ohlcv` — при `end=today` фактический конец = последний завершённый бар (документируем). В `fetch_candles` `until` зажимаем `min(hi, now())`, чтобы не передавать в API будущее время при `end=today`.
- **`min_bars` остаётся**, но считается **внутри окна**; его help это отражает. Поведение при коротком окне и низком `min_bars` — см. §3.7 (предупреждение + подсказка, на сколько недель увеличить период).
- **`log_return` на первой дате окна = NaN** (предыдущий close вне окна не используем — никакой утечки данных извне периода).
- **Дефолты резолвятся в `RunService.enqueue`** (единая точка для TUI/API/будущего MCP) и персистятся в `run.sample` → прогон воспроизводим после рестарта/очереди. Runner дополнительно нормализует защищённо (legacy-прогоны). API/TUI валидируют период заранее для понятного 400/сообщения в UI.
- **`SampleKey.as_of` не меняем** (`moscow_today()`): исторические окна пересобираются раз в день. Утверждение «это только чтения из ClickHouse» не совсем точное: `_collect_universe` всегда запрашивает карточки бумаг через `api.instruments.shares`; свечи при `covered` не докачиваются, но каталог обновляется. Это приемлемо.
- **Схема ClickHouse не меняется.** Отдельной таблицы покрытия нет: `covered` срабатывает только при строгом охвате сохранённых границ, иначе честно делаем дешёвый `backfill`/`topup` (см. §3.5). Границы на выходных/праздниках могут приводить к повторному дешёвому API-вызову — это допустимо и задокументировано.
- **Папка результатов игнорируется git** (`.gitignore`), в пользовательскую навигацию/конфиг не выносится; путь к ней показывается кликабельной ссылкой в чате, клик копирует путь.

---

## 2. Целевой поток данных (после изменений)

```
TUI /run ─┐                                  API POST /api/runs ─┐
          ▼                                                      ▼
  (ранняя валидация периода для UX)  →  RunService.enqueue
                                           resolve_period(sample) → concrete start/end (ISO-строки),
                                           валидация, нормализация sample
                                           Run{save_charts, session_name, sample{start_date,end_date}}
                                           → persist → advance
                         ▼ worker-thread
  _execute: results_dir = results_root/<session>/<run> (если run.save_charts; НЕ создавать)
                         ▼
  _invoke_runner(..., results_dir=results_dir)
     ├─ live:  with_analytics_store → run_experiment(..., on_artifact, results_dir)
     │            SampleKey{…, start, end} → SampleCache → MarketService.build_sample
     │            ingest_ticker(start,end): initial/backfill/topup/refresh/covered
     │            read_candles_bulk(start,end) → clean_ohlcv(today) → panel ⊆ [start,end]
     │            analyze() → chart_specs() (всегда)
     │            если results_dir: plot() → только PNG в results_dir
     │            on_artifact({kind:"real_charts", status, path, files, ...})
     └─ demo:  demo_run_experiment → ChartSpec→PNG exporter (все 10 видов) → тот же artifact
                         ▼
  RunService._finish → Run{artifacts, summary, charts, message}
                         ▼
  TUI RunController.poll → sync_links(chat/run):
      если есть written/partial artifact с PNG → идемпотентно добавить link-entry в чат-владелец
      если status=error/empty → ссылки нет; warning в run.message (жёлтый, как «недостаточно данных»)
                         ▼
  клик по ссылке → app.copy_results_path(path) → буфер обмена + toast «Ссылка на папку скопирована»
```

---

## 3. Блок A — Период [start, end]

### 3.1 Каталог параметров (`tinvest/catalog.py`)

- `FieldType` расширяем: `Literal["number","integer","boolean","string","date"]`.
- В `SAMPLE_FIELDS` добавляем **перед** существующими полями:

```python
FieldSpec("start_date", "Начало периода", "date", None, required=False,
          help="ГГГГ-ММ-ДД. Пусто = конец − 730 дней"),
FieldSpec("end_date", "Конец периода", "date", None, required=False,
          help="ГГГГ-ММ-ДД. Пусто = сегодня (Москва)"),
```

- У `min_bars` help: «Минимум баров на тикер внутри выбранного периода».
- `None`-дефолт = «скользящий дефолт», конкретные даты появляются только в `run.sample`. Комментарий «окно — константа коллектора» удаляем.
- `sample_defaults()` начнёт отдавать `{"start_date": None, "end_date": None, ...}` — TUI-бутстрап чатов подхватит автоматически.

### 3.2 Новый модуль `tinvest/execution/period.py` (чистый, без I/O)

```python
DEFAULT_WINDOW_DAYS = MARKET_HISTORY_DAYS  # 730, реэкспорт константы

def parse_date(raw: str) -> date            # ISO YYYY-MM-DD + DD.MM.YYYY; ValueError с русским текстом
def resolve_period(sample: Mapping, *, today: date | None = None) -> tuple[date, date]
    # end = parse(sample["end_date"]) or moscow_today()
    # start = parse(sample["start_date"]) or end - DEFAULT_WINDOW_DAYS
    # валидация: start <= end; end <= today; start >= 1990-01-01
def period_bounds(start: date, end: date) -> tuple[datetime, datetime]
    # lo = start 00:00 MSK → UTC; hi = (end+1d 00:00 MSK − 1ms) → UTC
def validate_period(start: date, end: date, *, today=None) -> None   # для cross-field в TUI/API
def estimate_trading_days(start: date, end: date) -> int  # число будних дней (верхняя оценка)
def short_period_hint(start: date, end: date, *, min_bars: int, available_bars: int | None = None) -> str | None
    # если баров < 252 (или < min_bars): текст предупреждения/подсказки;
    # deficit = 252 - bars; недели = ceil(deficit / 5); «Не хватает N баров — увеличьте период минимум на K нед.»
    # (для available_bars=None используется estimate_trading_days)
```

`resolve_period`/`validate_period` используются в API/TUI для ранней проверки, а нормализация дат в `run.sample` — в `RunService.enqueue` (§3.9). Runner вызывает defensively для старых queued-прогонов без дат.

### 3.3 `SampleKey` / кэш / мета (`execution/model.py`, `execution/sample.py`)

```python
@dataclass(frozen=True)
class SampleKey:
    as_of: date; min_bars: int; return_jump: float; refresh: bool
    tickers: tuple[str, ...]
    start: date   # новые обязательные поля
    end: date
```

- Обязательные (не `None`-дефолты) — двусмысленность «всё история vs окно» запрещена.
- Кэш сам разделит периоды (ключ включает даты). Лог `get_or_build` дополняем `start/end`.
- `sample_meta()` добавляет `"period": {"start": key.start.isoformat(), "end": key.end.isoformat()}` рядом с фактическими границами панели. **Важно:** `sample_meta` должен безопасно работать с тестовыми двойниками без `.key` (или обновить `test_runs_store.py`, где вызывается `sample_meta(SimpleNamespace(panel=panel))`).
- `identity.py`: проверено — `sample_content_id` хэширует байты `panel`/`market`, ключ не нужен; период различается сам, если панель разная. Схема не меняется.

### 3.4 Клиент API (`client/candles.py`)

- `fetch_candles(..., since=None, until: datetime | None = None)`: `end = min(until, now())` при заданном `until` (с приведением naive → UTC), иначе `now()`. Существующие дефолты сохраняются байт-в-байт.
- `FetchConfig` не трогаем (`lookback_days` остаётся для legacy-пути `research`).

### 3.5 Ingest (`market/ingest.py`)

`ingest_ticker(..., refresh, start: date, end: date)`; `_plan(state, refresh, start, end)` — **без таблицы покрытия и без эвристики по календарю**:

| stored rows | refresh | условие | mode | API-окно | allow_empty |
|---|---|---|---|---|---|
| none | any | — | `initial` | `[lo, hi]` | no |
| some | true | — | `refresh` | `[lo, hi]` | no |
| some | false | `min_time > lo` | `backfill` | `[lo, hi]` (один вызов покрывает голову+хвост, upsert идемпотентен) | yes |
| some | false | `max_time < hi` | `topup` | `[max_time, hi]` | yes |
| some | false | иначе (сохранённый диапазон строго охватывает `[lo,hi]`) | `covered` | **без API-вызова**, `n_fetched=0` | — |

- `lo, hi = period_bounds(start, end)`; `hi` передаётся в `fetch_candles(until=hi)` (клиент зажмёт к `now()`).
- **Честное ограничение:** свечи есть только в торговые дни, поэтому если `start`/`end` — выходной/праздник, `min_time > lo` или `max_time < hi` останется истинным, и каждый прогон будет делать дешёвый `backfill`/`topup` с `allow_empty=True`. Это приемлемо; не изобретаем ложный `covered`. `covered` срабатывает только при строгом охвате сохранённых границ (и это покрыто тестом).
- Инвариант «накопленная история никогда не удаляется/не сужается» сохраняется; `MARKET_HISTORY_DAYS` остаётся константой дефолтного окна и упоминается в help.
- `refresh` обновляет только выбранное окно `[lo,hi]`; stored history вне окна не трогается.
- Обновить docstring-таблицу модуля.

### 3.6 Чтение и сборка (`clickhouse/candles.py`, `market/service.py`)

- `read_candles_bulk(..., start: datetime | None = None, end: datetime | None = None)` — те же условия `time >= / time <=`, что уже есть в `read_candles_daily` (переиспользовать паттерн построения SQL). При `None` условия не добавляются (старые тесты на точный набор параметров не ломаются).
- `MarketService._build`: оба вызова `read_candles_bulk` (каталог и панель) получают `period_bounds(key.start, key.end)`. `ingest_ticker` получает `start=key.start, end=key.end`.
- `clean_ohlcv(today=moscow_today())` **не меняется**: сегодняшний незавершённый бар отбрасывается как и раньше; фильтр окна делает всё остальное.
- `min_bars`/turnover считаются по окну — help поля задокументирован.

### 3.7 Runner (`execution/runner.py`) — период, предупреждения, результаты

- В `_execute`: `start, end = resolve_period(sample)` → в `SampleKey`. Старый комментарий про игнорируемый lookback убрать.
- Сигнатура: `run_experiment(..., on_artifact: Callable[[dict], None] | None = None, results_dir: Path | None = None)` — `on_artifact` сейчас отсутствует, его нужно явно добавить и пробросить через `_execute` в `_run_*` (и в `with_analytics_store`, см. §4.4).
- **Короткое окно / `min_bars`:** после сборки выборки (если панель не пуста) считаем фактическое число торговых дней `n_bars = panel["time"].nunique()` и при `n_bars < 252` **или** `key.min_bars < 252` добавляем в `result["message"]` жёлтое предупреждение вида: «Период слишком короткий (N торговых баров при рекомендуемом минимуме 252): результаты могут быть менее надёжными. Не хватает K баров — увеличьте период минимум на W нед.» (W = `ceil(K/5)`, подсказка через `short_period_hint`). Если `min_bars` явно ниже 252 — отдельная фраза о сниженном пороге надёжности.
- Если панель пуста из-за `min_bars`/короткого окна, сообщение ошибки «нет данных ни по одному тикеру» дополняется той же подсказкой (сколько недель добавить или что уменьшить `min_bars`), беря оценку баров из `estimate_trading_days`, если фактических нет.
- `results_dir: Path | None` — новый параметр, пробрасывается во все `_run_*` (см. Блок B).

### 3.8 TUI-параметры

- `tui/params.py::parse_field`: ветка `date` — пусто + `required=False` → `None`; иначе `parse_date`, нормализуем к строке `"YYYY-MM-DD"` (в sample храним строки — JSON-дружелюбно). Ошибки русским текстом.
- `sample_field_by_name`: переписать на `asdict(field)` (сейчас вручную перечисляет атрибуты и потеряет `help`/новый тип).
- Cross-field проверка `start<=end`, `end<=today`: в `ParamFormScreen._save` (по образцу проверки compare/ticker) и в `_apply_set` (для формы и `/set`) через общий `validate_period`. Проверка идёт против **эффективных** значений (пустое = дефолт).
- `tui/widgets/param_form.py`: для `type=="date"` — `Input(type="text", placeholder="ГГГГ-ММ-ДД")`; help-текст уже рендерится существующим механизмом.
- `/params show` показывает даты как есть (пусто = «—»); help полей объясняет дефолты.

### 3.9 API и сервис

- **`RunService.enqueue` — единая точка нормализации выборки:** если `sample` передан, вызвать `resolve_period(sample)` (ошибка `ValueError` пробрасывается), записать нормализованные ISO-даты `start_date`/`end_date` обратно в копию sample, сохранить в `Run`. API/TUI по-прежнему валидируют раньше для UX, runner — defensively.
- API `start_run`: `ValueError` → 400 (механизм уже есть); `sample = dict(body.sample)` (без мутации тела). `RunRequest` пополняется `save_charts: bool | None = None`.
- `RunService.enqueue/start(..., save_charts: bool = True, session_name: str | None = None)`.
- Источник `save_charts` для API: `body.save_charts` если задан, иначе env `TINVEST_SAVE_REAL_CHARTS` (дефолт `1`); для TUI — режим `TuiSettings.output_mode == "save"`.

---

## 4. Блок B — Сохранение реальных графиков (только PNG)

### 4.1 Layout и именование

```
<cwd запуска сервиса>/results/               (override: TINVEST_RESULTS_DIR)
  <slug(имя_чата)>_<chat_id[:8]>/            ← сессия TUI; при пустом имени — chat_id[:8]
    20261214_134502_correlation_ab12cd34/    ← YYYYMMDD_HHMMSS (MSK, run.created_at) + experiment + run_id[:8]
      task3_heatmap.png ...                  ← имена файлов как в analytics; больше НИЧЕГО (без CSV/meta.json)
  api/                                       ← сессия для API-прогонов (chat_id=None)
    20261214_134711_volume_ef56ab78/...
```

- Slug: оставить `[A-Za-z0-9А-Яа-яЁё_-]`, остальное → `_`, схлопнуть повторы, обрезать до 40 символов, guard против Windows-резервов (`CON`, `PRN`, `AUX`, `NUL`, `COM1`…), `..`, хвостовых точек/пробелов и пустой строки. Якорь — id: переименование чата **не** двигает старые папки; для новых прогонов используется `run.session_name` (снапшот имени на enqueue).
- Уникальность папки прогона гарантирует run_id; коллизии TUI+API в одном cwd исключены.
- В папке прогона — **только PNG-файлы графиков**. `meta.json` не пишем: весь провенанс уже в `Run` (run.json/store) и в `run.artifacts`. Артефакт `real_charts` содержит `path`, `files` (фактические PNG), `n_files`, `status`.
- **Ленивое создание**: `results/` и подпапки создаются только в момент первого успешного сохранения PNG. При выключенном режиме — ни одного `mkdir`. Если `plot()` не создал ни одного PNG — пустую папку не оставляем (`rmdir` best-effort).
- В корневой `.gitignore` добавляем `results/` (и `src/backend/results/` при необходимости), чтобы папка результатов не попадала в git.

### 4.2 Корень результатов (`common/paths.py`)

```python
def launch_results_root() -> Path:
    raw = os.getenv("TINVEST_RESULTS_DIR", "").strip()
    return (Path(raw) if raw else Path.cwd() / "results").resolve()
```

- Старый `results_root()`/`default_output_dir()` **не трогаем** (legacy research-путь).
- `RunService.__init__(..., results_root: Path | None = None)` фиксирует `launch_results_root()` в момент создания сервиса; тесты инжектят `tmp_path`.
- **Порядок загрузки env:** в `api/runs.py` `run_manager` создаётся при импорте, а `_load_env()` вызывается позже в `create_app`; в `tui/cli.py` demo-ветка `load_env()` не вызывает. Нужно гарантировать загрузку `.env` до создания сервиса (или резолвить root лениво), иначе `TINVEST_RESULTS_DIR`/`TINVEST_SAVE_REAL_CHARTS` из `.env` не подхватятся.

### 4.3 Флаг режима: персистентный, на прогоне

- `Run` (+`to_dict`/`from_dict`): `save_charts: bool = True`, `session_name: str | None = None` (снапшот имени чата на enqueue; сервису для slug он нужен, т.к. сервис не знает чаты). `SCHEMA_VERSION 2→3`; старые файлы → `True`/`None`.
- Источники:
  - TUI: единый `TuiSettings.output_mode` (`data` по умолчанию / `charts` / `save`); `save_charts = (output_mode == "save")` → `RunController.enqueue(..., save_charts=..., session_name=chat.name)`.
  - API: `body.save_charts` если задан, иначе env `TINVEST_SAVE_REAL_CHARTS` (дефолт `1`; парсить `0/false/off/no` как false).
- Персист на прогоне ⇒ очередь/рестарт/recover сохраняют решение; `results_dir` детерминированно вычисляется из полей Run в `_execute`.
- Legacy fallback имени сессии: `chat_id` есть, `session_name` пуст → папка `chat_id[:8]`; `chat_id=None` → `api`.

### 4.4 Проброс в runner

- `RunService._execute`: если `run.save_charts` → `results_dir = results_root / session_folder / run_folder` (**не создавать** — создаст saver/plot) и передать `results_dir=` в `_invoke_runner`.
- `_OPTIONAL_KWARGS += ("results_dir",)` — legacy/строгие раннеры не ломаются (тест `test_invoke_runner_strips...` расширяем).
- **`clickhouse/wiring.py`** — не `**kwargs`-прокладка, а обёртка с явной сигнатурой. Обновить: принимать `results_dir` и `on_artifact`, пробрасывать оба во внутренний `run_experiment`; сохранить текущую аккумуляцию clickhouse-артефактов через `on_sample`, не задваивать `real_charts` при возврате `result["artifacts"]` (проверить, что `_finish` получает каждый артефакт один раз).
- **`tui/demo.py`**: `demo_run_experiment(..., results_dir: Path | None = None, on_artifact=None)`; при `results_dir` рендерит ChartSpec в PNG и шлёт тот же artifact с теми же статусами.

### 4.5 Сохранение в runner — единый хелпер (`tinvest/execution/figures.py`)

```python
def save_analysis_figures(analysis, out_dir: Path) -> list[str]:
    # 0) Конфиг analysis уже создан с итоговыми путями/None (см. таблицу); подмену после analyze не делаем
    # 1) matplotlib backend должен быть Agg (MPLBACKEND=Agg ставится до импорта analytics/entrypoints);
    #    force-переключение в worker-потоке после импорта pyplot не используем без необходимости
    # 2) fig = analysis.plot(); finally: plt.close(fig) (а также закрыть все оставшиеся фигуры pyplot)
    # 3) files = sorted(p.name for p in out_dir.glob("*.png"))  ← фактические, не ожидаемые
    # 4) если files пусто — попытаться rmdir пустую out_dir
```

Пути в конфигах **до** `analyze()` (конфиги frozen; `vol_forecast.analyze()` использует `output_dir`):

| Эксперимент | Конфиг при `results_dir` | Конфиг при `results_dir=None` |
|---|---|---|
| distribution | `figures_dir=results_dir` (сделать поле `Path | None`; `plot()` при `None` не вызывается) | `figures_dir=None`; `plot()` не вызываем, `TemporaryDirectory` убрать |
| volume | `figure_path`, `lead_vol_figure_path`, `coefficients_figure_path` → PNG в `results_dir` | все `None` |
| correlation | `heatmap_path`, `rolling_path`, `regimes_path`, `compare_scatter_path`, `compare_cumulative_path`, `compare_rolling_path` → PNG в `results_dir` (compare-файлы появятся только при активном compare) | все `None` |
| hypotheses | `acf_path`, `reject_share_path`, `weekday_path` → PNG | все `None` |
| vol_forecast | `output_dir=None` (**обязательно**, чтобы `analyze()` не писал CSV/txt!), `roc_path`, `importance_path`, `calibration_path` → PNG в `results_dir` | `output_dir=None`, все пути `None` |

Порядок: `analyze()` → `chart_specs()` (всегда) → если `results_dir`: `plot()` в **try/except Exception**, `plt.close` в finally. Статусы артефакта `real_charts`:

- `written` — `plot()` завершился без ошибки и есть ≥1 PNG;
- `partial` — `plot()` упал после того, как уже появились PNG: в артефакте фактические `files` + `error`; в `result["message"]` добавляется предупреждение;
- `empty` — `plot()` не упал, но PNG нет (штатные случаи: `vol_forecast` не прошёл gate и удалил пути; `volume` при `n_tickers=0` не сохраняет файлы); ссылку не постим;
- `error` — `plot()` упал, PNG нет; ссылку не постим.

При `empty`/`error`/`partial` в `result["message"]` добавляется предупреждение тем же каналом и того же вида, что сообщения о недостатке данных у volume/vol_forecast («⚠ Не удалось создать графики: …» / «Графики не построены: …»), отображается жёлтым в `RunCard`; **прогон остаётся DONE**, статус ошибки эксперимента не ставится. `logger.exception` — в лог. `on_artifact` вызывается сразу (существующий `_append_artifact` персистит, переживает последующие ошибки).

### 4.6 Demo — экспорт всех видов ChartSpec (`tinvest/charts/export.py`)

- Новый модуль `tinvest/charts/export.py`: `export_charts(charts: list[dict], out_dir: Path) -> list[str]` — рендер ChartSpec→PNG через matplotlib Agg **для всех 10 видов**: `line`, `histogram`, `scatter`, `boxplot`, `errorbar`, `heatmap`, `dual_line`, `bar`, `grouped_bar`, `qq_grid` (панели `qq_grid` рекурсивно). Неизвестный вид — пропустить с записью в лог/warning, не падать; экспортер не должен писать ничего кроме PNG.
- `demo_run_experiment` при `results_dir` вызывает `export_charts` из `result["charts"]`, стримит тот же artifact (`real_charts`, статусы `written/partial/empty/error`), добавляет warning в `message` при ошибке/пустом результате. `--demo` без сохранения не импортирует matplotlib на старте (импорт ленивый).
- Тесты на все 10 видов и на неизвестный kind.

### 4.7 Итог в Run

- Artifact `real_charts` персистится сразу (существующий `_append_artifact`).
- `RunService._finish` больше ничего не дописывает в папку результатов (meta.json отменён). API-клиенты видят путь/файлы/статус в `run.artifacts` (`to_dict` уже сериализует). Новых эндпоинтов не требуется.

---

## 5. Блок C — Кликабельная ссылка и копирование пути

### 5.1 Запись в чат (идемпотентно, через persist-результаты)

- `ENTRY_KINDS += "link"`. `ChatEntry(kind="link", run_id=..., text="Графики сохранены: N PNG", data={"path": str(dir), "files": [...]})`. Старые файлы читаются как раньше; неизвестный kind у старого кода → info (безопасно).
- **Сообщение попадает в чат-владелец прогона, а не в текущий.** `ChatController` расширяем:
  ```python
  def add_to(self, chat_id: str, entry: ChatEntry) -> bool
  def ensure_link_entry(self, chat_id: str, run: Run) -> bool
      # идемпотентно: если в чате уже есть entry kind="link" с run_id == run.id — no-op
      # источник истины — run.artifacts: последний real_charts artifact со status in {"written","partial"}
      # и непустыми files; иначе ничего не добавляем
  ```
- Синхронизация ссылок не зависит от того, был ли прогон в watcher'е: `ensure_link_entry` вызывается:
  1. в `_on_run_finish(run)` (для текущего/фонового чата, если чат существует);
  2. при открытии/перестройке чата (`_rebuild_transcript`/`_after_chat_open`) для всех `run`-entries чата — так ссылки появляются и после рестарта TUI, и для прогонов, завершившихся/восстановленных из очереди, пока чат не был открыт, и для recovered/offline-прогонов.
- Если прогон `empty`/`error` — ссылку не создаём; предупреждение уже в `run.message` (жёлтый warning в `RunCard`, как при «недостаточно данных»). Дубликатов link-entries при повторных poll/rebuild быть не должно (дедуп по `run_id`).
- Для текущего чата после добавления записи — дорисовать виджет в транскрипт (существующий путь `_add_entry`/append); для чужого/закрытого — только персист. `run.chat_id is None` (API) → ничего в чат не пишем.

### 5.2 Виджет-ссылка (`tui/widgets/transcript_entry.py`)

- `link_widget(entry, index) -> LinkEntry(TranscriptEntry)`: отображает «📁 Графики сохранены: N PNG» и **путь к папке** как кликабельную ссылку (полный путь, подчёркнутый cyan).
- **Клик по ссылке:** на `LinkEntry.on_click` (без Ctrl, `event.stop()`), если путь задан → `app.copy_results_path(path)`: `copy_to_clipboard(path)` и transient toast `notify("Ссылка на папку скопирована", timeout=2)`. Логики открытия папки, subprocess, IDE/ФМ и OSC 8 нет.
- Фокус/Enter на ссылке можно оставить как доступность, но **отдельной slash-команды нет**.
- `link_widget` не должен ломать прокрутку колесом; учесть, что `TranscriptEntry` по умолчанию `can_focus=False`.

### 5.3 Существующий `/open` не меняется

- `/open <id>` и связанные `/summary`, `/charts`, `/clone` остаются как есть («вставить сохранённый прогон в ленту»). Никаких новых команд открытия папки не добавляем; `registry.py` и `completion.py` в этой части не трогаем.

### 5.4 Копирование пути

- Отдельного модуля-открывалки и переменной `TINVEST_OPEN_CMD` нет. Содержимое буфера — строка пути к папке результатов (как в `link-entry.data["path"]`); существование папки на момент клика не проверяется.

---

## 6. Блок D — Настройки, команды, конфигурация

- `TuiSettings.output_mode`: единый выбор из `("data","charts","save")` — `data` (по умолчанию) скрыто в TUI, `charts` показывать в TUI, `save` сохранять PNG с папкой и ссылкой. Отдельного флага `save_real_charts` и строки «Реальные графики» нет; строка «Режим вывода» в `SettingsScreen._rows()` применяет `app.set_output_mode_now(...)`.
- `/params show` покажет даты автоматически.
- Env (документировать в обоих `.env.example`): `TINVEST_RESULTS_DIR`, `TINVEST_SAVE_REAL_CHARTS` (дефолт 1). Также обеспечить загрузку `.env` до создания `RunService` (API и demo TUI).
- Entrypoints (`tui/cli.py`, `api/__main__.py`): `os.environ.setdefault("MPLBACKEND", "Agg")` до импорта раннеров/analytics; дополнительно надёжно выставить до импорта analytics в `execution/runner.py` (или в точке входа), т.к. `pyplot` импортируется уже в analytics-модулях. Dockerfile уже ставит Agg.
- `docker-compose.yml`: том `./results:/app/results` (cwd контейнера = `/app`), комментарий что путь в artifact — контейнерный, на хосте смотреть в смонтированной папке.
- `.gitignore`: добавить `results/`, чтобы папка результатов не попадала в git (в т.ч. при запуске из корня репозитория и из `src/backend`).

---

## 7. Совместимость

| Артефакт | Поведение |
|---|---|
| Старые чаты без дат | Бутстрап подставит `None`-дефолты; резолв в `RunService.enqueue` |
| Старые queued-прогоны без дат | Runner резолвит на исполнении (end=сегодня исполнения) — задокументировать |
| `run.json` schema 2 | `from_dict`: `save_charts=True`, `session_name=None` |
| Старые `SampleKey`-конструкторы в тестах | Сломаются (поля обязательные) — обновить: `tests/conftest.make_bundle`, `test_analytics_small_sample._bundle`, `test_market_service._key`, `test_execution_portfolio`, а также `test_runs_store.py` (`sample_meta` вызван с `SimpleNamespace(panel=panel)` без `.key`) |
| `test_market_ingest.py` | Вызывает `ingest_ticker(...)` без `start/end` — обновить вызовы/ожидания под новую таблицу §3.5 |
| `test_clickhouse_wiring.py` | Обновить под проброс `results_dir`/`on_artifact` без дублей |
| Legacy research (`build_universe`, `load_panel`, `ResearchConfig.lookback_days`) | Не трогаем; `MARKET_HISTORY_DAYS` остаётся |
| ClickHouse DDL | Без изменений; `sample_content_id` не меняем (проверено) |
| Существующий `/open` | Поведение сохраняется; тесты вставки прогона не меняются |
| Прогоны с `sample={"lookback_days":30}` в тестах | Неизвестные ключи игнорируются как и сейчас |

---

## 8. Карта изменений файлов

**Новые:** `execution/period.py`, `execution/figures.py`, `charts/export.py`, тесты (см. §9).

**Изменяемые:**

| Файл | Что |
|---|---|
| `catalog.py` | FieldType `date`, 2 поля в SAMPLE_FIELDS, help `min_bars` |
| `execution/model.py` | SampleKey.start/end, sample_meta.period (безопасно к `.key`) |
| `execution/runner.py` | resolve_period, `on_artifact` + `results_dir`, plot-хуки, убрать temp у distribution, предупреждения короткого окна/min_bars |
| `execution/sample.py` | лог ключа (поведение кэша само) |
| `client/candles.py` | `until` + clamp к `now()` |
| `market/ingest.py` | start/end, план backfill/topup/covered без таблицы покрытия, until |
| `clickhouse/candles.py` | bounds в `read_candles_bulk` |
| `market/service.py` | проброс периода в ingest+оба bulk-read |
| `runs/models.py` | save_charts, session_name, schema 3 |
| `runs/service.py` | results_root, нормализация периода в enqueue, enqueue-параметры, results_dir kwarg; meta.json не пишем |
| `api/app.py` | нормализация sample через сервис/валидация, save_charts |
| `api/runs.py` | загрузка env/резолв root до создания сервиса (если нужно) |
| `tui/cli.py`, `api/__main__.py` | MPLBACKEND, загрузка env до сервиса (в т.ч. demo) |
| `tui/settings.py`, `widgets/settings_modal.py` | единый режим графиков data/charts/save (унаследованный save_real_charts мигрирует) |
| `tui/params.py` | date-ветка, asdict, cross-validate |
| `tui/widgets/param_form.py` | date-инпуты, cross-field ошибки |
| `tui/chats.py` | kind link, `add_to`, `ensure_link_entry` |
| `tui/widgets/transcript_entry.py` | link_widget, клик копирует путь |
| `tui/app.py` | `_on_run_finish` + backfill ссылок из артефактов, `copy_results_path`, единый `set_output_mode_now`; `/open` не трогаем |
| `tui/controllers/runs.py` | проброс save_charts/session_name в enqueue |
| `tui/demo.py` | results_dir/on_artifact, экспорт ChartSpec всех видов |
| `clickhouse/wiring.py` | явный проброс results_dir/on_artifact без дублей |
| `common/paths.py` | `launch_results_root` |
| `.gitignore` | `results/` |
| `.env.example` ×2, `docker-compose.yml` | env-доки, том results |
| `tests/conftest.py` и перечисленные тесты §7 | обновление контрактов |

`tui/commands/registry.py` и `tui/commands/completion.py` **не меняются** (новой команды нет).

---

## 9. План тестов (обязательный минимум)

1. **period**: дефолты (end=today, start=end−730), обе границы включительно на MSK-краях, `start>end`/future-end/мусор → ошибки; `DD.MM.YYYY`; расчёт `short_period_hint` (дефицит баров → недели, в т.ч. «5 баров → 1 неделя»).
2. **SampleCache**: разные периоды → разные bundle; тот же период → reuse; sample_meta.period; `sample_meta` с минимальным объектом.
3. **ingest**: таблица §3.5 целиком; `covered` без API-вызова только при строгом охвате; выходной на границе → честный backfill/topup (документировать в тесте); `until` в fetch и clamp к `now()`.
4. **bulk read**: SQL содержит bounds-параметры при заданных границах и не содержит при `None` (FakeClient-паттерн).
5. **service**: панель ⊆ окна; min_bars по окну; сегодняшний бар отброшен при end=today; период в sample_meta; пустая панель из-за короткого окна даёт подсказку про недели/min_bars.
6. **runner saving**: включено → PNG существуют, в папке **только PNG** (нет CSV/txt/meta.json); выключено → ни одной папки; `plot()` бросает → DONE + warning в message + error-artifact; частичный успех → partial + фактические файлы; `plot()` без файлов (volume 0 моделей / vol_forecast gate fail) → empty, папки/ссылки нет, warning; `vol_forecast` не пишет CSV; distribution с `figures_dir=None` не падает; короткое окно/min_bars<252 → warning в message.
7. **RunService**: `results_dir` стрипается для строгого раннера; save_charts/session_name round-trip; recover queued сохраняет флаг; нормализация дат в enqueue; `with_analytics_store` пробрасывает и не дублирует артефакты; env/root.
8. **TUI**: link-entry идёт в чат-владелец при активном другом чате; идемпотентность (нет дублей при повторном finish/rebuild); backfill ссылки после рестарта/офлайн-завершения/queued-прогона; клик по ссылке копирует путь в буфер и показывает toast «Ссылка на папку скопирована»; существующий `/open` работает как раньше; date-валидация формы и `/set`.
9. **Клик по ссылке**: буфер обмена получает путь из `link-entry.data["path"]`, toast показывается; открытие папки/opener отсутствует.
10. **API**: нормализованные даты персистятся; невалид → 400; save_charts override/env; `/api/experiments` отдаёт date-поля.
11. **demo exporter**: все 10 видов ChartSpec рендерятся в PNG; неизвестный kind не роняет; demo-сохранение создаёт только PNG и шлёт artifact.
12. Регресс: обновлённые существующие тесты из §7.

---

## 10. Фазы реализации (каждая мерджабельна)

1. **Период**: catalog→period.py→SampleKey→client/ingest/read→service→runner (включая предупреждения)→API/TUI-валидация + тесты 1–5, 10(даты), обновление тестов §7.
2. **Сохранение**: paths/.gitignore→Run/RunService→runner figures (только PNG, статусы)→artifacts→settings/env→demo exporter + тесты 6–7, 10(flag), 11.
3. **Ссылка**: chats.add_to/ensure_link_entry→link widget (клик копирует путь + toast)→_on_run_finish + backfill→settings row + тесты 8–9.
4. **Обвязка**: .env-доки, compose-том, полный прогон, ручная приёмка (вкл. копирование пути по клику, выключенный режим, отсутствие лишних файлов).

---

## 11. Риски и подводные камни (передать реализатору явно)

- **Часовые пояса**: границы окна — московские дни в UTC; не сравнивать naive/aware; `end`-бар с внутридневным timestamp покрыт `+1d−1ms`; `until` зажимать к `now()`.
- **Семантика min_bars изменилась** (окно, не вся история) — предупредить в help; при коротком окне/<252 баров давать жёлтое предупреждение с расчётом «сколько недель добавить» (5 торговых баров ≈ 1 неделя), а не молчаливый пустой результат.
- **Первый return окна = NaN** — не «чинить» подтягиванием бара извне окна.
- **Ingest без магии покрытия**: `covered` только при строгом охвате границ; выходные/праздники на границе дают дешёвый повторный backfill/topup — это нормально.
- **Только PNG**: не писать CSV/txt/meta.json в results; у `vol_forecast` `output_dir=None`, иначе `analyze()` высыпет CSV; артефакт перечисляет только фактические PNG.
- **Статусы графиков**: `written/partial/empty/error`; пустой результат не должен создавать пустую папку или ссылку; ошибка создания графиков — жёлтое предупреждение в `run.message` (как «недостаточно данных»), прогон остаётся DONE.
- **pyplot**: Agg до импорта analytics, только в единственном run-worker, `plt.close` в finally; `--demo` без сохранения не импортирует matplotlib на старте.
- **Никаких mkdir при выключенном режиме** (включая корень results).
- **Ссылка в чужой чат** — `add_to` обязателен; синхронизация ссылок идемпотентна и бэкфиллится из `run.artifacts` при открытии чата, чтобы не терять ссылки после рестарта/очереди/завершения без watcher'а.
- **Клик по ссылке**: обычный клик (без Ctrl) копирует путь в буфер и показывает transient toast; `link=file://…` (OSC 8) не используется; существующий `/open` не трогать.
- **Очередь/рестарт**: results_dir детерминирован от персистентных полей Run; нормализация периода в enqueue.
- **Env до сервиса**: `TINVEST_RESULTS_DIR`/`TINVEST_SAVE_REAL_CHARTS` должны читаться после загрузки `.env` (учесть порядок импорта `api/runs.py` и demo-ветку `tui/cli.py`); `.gitignore` содержит `results/`.
- **Безопасность запуска**: slug защищён от Windows-резервов и `..`; путь из ссылки только копируется в буфер, без запуска команд.
- **`VERIFY`-файлы прочитаны**: `clickhouse/wiring.py` (явная сигнатура — обновить!), `tui/demo.py` (отдельный runner — нужен exporter), `clickhouse/identity.py` (контентный хэш, менять не надо), `analytics/vol_forecast.py` (`output_dir` пишет CSV — отключить), `tests/conftest.py`.
