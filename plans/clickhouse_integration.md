# Интеграция ClickHouse в tinvest — спецификация v1

Статус: **к реализации**. Заменяет §3–§5 первой редакции плана.
Область: аналитическое хранилище сэмплов (`panel_daily`, `market_daily`).
Метаданные прогонов остаются в `RunStore` (file | postgres) — это не меняется.

## 0. Что изменилось относительно первой редакции

| # | Было | Стало | Причина |
|---|---|---|---|
| 1 | `ReplacingMergeTree(inserted_at)`, `ORDER BY (ticker, time)`, «текущий срез» неявно | Снапшот на сэмпл: `ORDER BY (sample_id, ticker, time)`, реестр `sample_publications` | Иначе исключённые тикеры и суженные окна навсегда остаются в таблице, а `sample_fingerprint` вне ключа — это «последний писатель», а не провенанс |
| 2 | Запись панели на **каждый** прогон | Публикация на **изменение содержимого** сэмпла; `early-exit` по реестру | Панель — свойство сэмпла, а не прогона; 5 экспериментов = 5 одинаковых полных вставок |
| 3 | Идемпотентность по `sample_fingerprint` из `sample_meta` | Идемпотентность по `sample_id` — хешу **содержимого** панели и рынка | `sample_meta` не включает `return_jump` и не замечает правок исторических цен |
| 4 | Хук в `execution/runner.py` | Колбэк `on_sample` в раннере + декоратор `with_analytics_store` в точках проводки | `runner.py` остаётся чистым аналитическим ядром; демо-раннер не оборачивается |
| 5 | `depends_on: clickhouse: service_healthy` | `depends_on` для ClickHouse отсутствует | Хранилище опционально по контракту |
| 6 | `CREATE DATABASE` внутри миграций | Bootstrap-коннект без `database` → `CREATE DATABASE` → рабочий клиент | `get_client(database=...)` падает с `UNKNOWN_DATABASE`, если БД ещё нет |
| 7 | Артефакты только в `_finish` | `on_artifact` в `RunService`, запись сразу после вставки | При отмене/падении данные в CH уже есть — история не должна об этом молчать |
| 8 | `wget --spider` healthcheck | `clickhouse-client --query 'SELECT 1'` | Бинарь гарантированно есть в образе; `--spider` в busybox — лотерея |

## 1. Инварианты

1. **Импорт без сети и без драйвера.** `import tinvest.clickhouse.publish` не импортирует `clickhouse_connect`; пакет `tinvest.clickhouse` не читает env на уровне модуля.
2. **Нет `TINVEST_CLICKHOUSE_HOST` — нет ClickHouse.** Публикация возвращает `[]`, ошибок нет, поведение приложения не меняется.
3. **`RunStore` не трогаем.** Метаданные, `sample_meta`, `charts`, `summary` — как раньше.
4. **ClickHouse — не источник истины для панели в v1.** parquet остаётся источником сборки; CH — опубликованный снапшот (фаза 3 перевернёт это).
5. **Публикация идемпотентна по `sample_id`.** Повторная запись того же сэмпла не создаёт новых строк после `FINAL` и не меняет активный срез.
6. **Публикация не валит прогон** по умолчанию; `TINVEST_CLICKHOUSE_REQUIRED=1` делает её обязательной (и тогда прогон падает **до** аналитики — публикация идёт сразу после сборки сэмпла).

## 2. Модель данных

### 2.1. Две идентичности сэмпла

- `sample_fingerprint` — **структурный** отпечаток из `execution.runner.sample_meta` (`sha256:` + 16 hex): тикеры, `start`, `end`, `len(panel)`. Уже пишется в `run.sample_fingerprint`, используется для сверки прогонов. **Не годится** как ключ идемпотентности: не включает `return_jump` и не замечает правок цен при том же числе строк.
- `sample_id` — **содержательный** хеш (`sha256:` + 32 hex) от канонизированных `panel` и `market` (см. §4.5). Используется как ключ публикации и как ключ сортировки в CH.

Связь: `sample_publications.sample_fingerprint` позволяет джойнить снапшот с `runs.sample_fingerprint` в PostgreSQL; `sample_id` — с `runs.artifacts`.

### 2.2. Снапшот вместо «текущего среза»

Каждый уникальный по содержимому сэмпл — отдельный набор строк `panel_daily` / `market_daily` с собственным `sample_id`. Старые снапшоты не удаляются.

Почему это правильный трейд для наших объёмов:

- панель ≈ 80 тикеров × ~1000 дней ≈ 60–80k строк; сжатый снапшот — единицы MB;
- десятки снапшотов (пользователь экспериментирует с `return_jump`, `lookback_days`, `max_names`) — это десятки MB, не проблема;
- исчезает класс ошибок «тикер выпал из universe, а строки остались»;
- `reader` больше не угадывает актуальность: активный снапшот — явная запись в реестре;
- фаза 4 (снапшоты на прогон) получается бесплатно — по `sample_id` на прогон.

Цена: запросы обязаны нести `sample_id` (или резолвить активный через реестр). Это скрыто в `reader.py`.

Почему не «фильтрация по актуальному universe»: активная выборка тикеров сама зависит от `universe.parquet` и параметров сэмпла, а `load_panel` пишет панель **из** паркетов — фильтровать CH по текущему universe значит каждый раз сверяться с источником, который CH призван разгрузить. Снапшот фиксирует результат сборки целиком, включая даты и джамп-фильтр, и остаётся самодостаточным.

Почему не «фильтрация по `sample_fingerprint`»: он структурный (§2.1) и не отличает панель с `return_jump=0.3` от `0.5` при том же наборе строк и дат. Ключом может быть только содержательный `sample_id`.

### 2.3. Реестр публикаций

`sample_publications` — одна строка на `sample_id`:

- `sample_id` — ключ;
- `sample_fingerprint` — структурный отпечаток для провенанса;
- `return_jump` — параметр фильтра, с которым собрана панель;
- `n_tickers`, `n_rows`, `panel_start`, `panel_end` — метаданные сэмпла;
- `published_at` (server-side `now64(3)`), `published_by` (`host:pid`);
- `content_schema` — версия алгоритма `sample_id` (для будущих изменений хеша).

**Активный срез** = строка с максимальным `published_at` (tie-break — `sample_id`). Никаких мутаций и флагов `is_active`.

Порядок записи: `panel_daily` → `market_daily` → `sample_publications`. Реестр — commit-marker: если процесс умер между вставками, строки реестра нет, следующая публикация перезапишет панель (дедуп `ReplacingMergeTree` схлопнет), реестр появится один раз.

## 3. DDL и миграции

### 3.1. Bootstrap (не миграция)

База создаётся **до** рабочего клиента, отдельным коннектом без `database`:

```sql
CREATE DATABASE IF NOT EXISTS `tinvest`
```

Имя берётся из `TINVEST_CLICKHOUSE_DB`, валидируется регуляркой `^[A-Za-z_][A-Za-z0-9_]*$` и экранируется бэктиками. В миграциях `CREATE DATABASE` нет.

### 3.2. Реестр миграций

```sql
CREATE TABLE IF NOT EXISTS ch_schema_migrations (
    version    String,
    applied_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(applied_at)
ORDER BY version
```

`ReplacingMergeTree`, а не `MergeTree`: два контейнера могут одновременно применить одну версию и оба вставить строку — дедуп по `version` схлопнет дубль. Чтение — `SELECT DISTINCT version`.

### 3.3. Финальная схема (`CH_MIGRATIONS[0]`)

```sql
-- Реестр опубликованных сэмплов. Активный срез = max(published_at).
CREATE TABLE IF NOT EXISTS sample_publications (
    sample_id          String,
    sample_fingerprint String,
    return_jump        Float64,
    n_tickers          UInt32,
    n_rows             UInt64,
    panel_start        DateTime64(3, 'UTC'),
    panel_end          DateTime64(3, 'UTC'),
    content_schema     UInt8 DEFAULT 1,
    published_by       String DEFAULT '',
    published_at       DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(published_at)
ORDER BY sample_id;

-- Дневная панель: один снапшот на sample_id.
CREATE TABLE IF NOT EXISTS panel_daily (
    sample_id          String,
    ticker             LowCardinality(String),
    time               DateTime64(3, 'UTC'),
    open               Float64,
    high               Float64,
    low                Float64,
    close              Float64,
    volume             Int64,
    lot                Int32,
    sector             LowCardinality(String),
    share_type         LowCardinality(String),
    log_return         Nullable(Float64),   -- NULL = отброшено jump-фильтром
    inserted_at        DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (sample_id, ticker, time);

-- Равновзвешенная рыночная серия того же снапшота.
CREATE TABLE IF NOT EXISTS market_daily (
    sample_id     String,
    time          DateTime64(3, 'UTC'),
    market_return Float64,
    n_names       Int32,
    inserted_at   DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (sample_id, time);
```

Обоснования, которые должны попасть в комментарии `schema.py`:

- **`sample_id` первым в `ORDER BY`** — все строки снапшота кластеризуются, `WHERE sample_id = …` читает один диапазон; дедуп `ReplacingMergeTree` работает в пределах `(sample_id, ticker, time)`, поэтому повторная публикация того же сэмпла идемпотентна, а разные сэмплы не конфликтуют.
- **Партиция по московскому месяцу** — торговая сессия живёт в `Europe/Moscow`; `toYYYYMM(time)` по UTC сдвигал бы последний торговый день месяца в предыдущую партицию.
- **`Nullable` только у `log_return`** — единственная колонка с законными пропусками. OHLCV после `clean_ohlcv` полны; нефинитные значения — ошибка данных, а не повод для NULL.
- **`LowCardinality`** для `ticker`/`sector`/`share_type` — словари и быстрые группировки.
- **`ch_schema_migrations` без `IF NOT EXISTS`-гонки** — DDL идемпотентен, advisory-lock в CH нет; это ограничение описано в docstring `migrate.py`.
- **`sample_fingerprint` в реестре, а не в `panel_daily`** — провенанс живёт там, где ему место (одна строка на сэмпл), и не раздувает ключ панели.

## 4. Пакет `tinvest/clickhouse/`

```
src/backend/tinvest/clickhouse/
├── __init__.py      # только docstring, никаких импортов
├── errors.py        # иерархия исключений
├── config.py        # ClickHouseSettings + clickhouse_settings()
├── schema.py        # CH_MIGRATIONS + MIGRATIONS_TABLE
├── migrate.py       # ensure_schema(client) — идемпотентно, без локов
├── client.py        # ленивый клиент, bootstrap БД, reset, ping
├── identity.py      # sample_content_id(bundle)
├── publish.py       # publish_sample(bundle, *, return_jump=None, force=False)
├── reader.py        # read_panel/read_market/read_publications/count_rows
├── wiring.py        # with_analytics_store(runner)
└── import_parquet.py# ручной backfill (CLI)
```

### 4.1. `errors.py`

```python
class ClickHouseError(RuntimeError):
    """Base class for every ClickHouse failure."""

class ClickHouseDisabled(ClickHouseError):
    """TINVEST_CLICKHOUSE_HOST is empty; the store is intentionally off."""

class ClickHouseUnavailable(ClickHouseError):
    """The server could not be reached; the cached client was reset."""

class ClickHouseStoreError(ClickHouseError):
    """Schema, conversion or insert failed."""

class SampleNotFound(ClickHouseError):
    """An explicit sample_id is absent from sample_publications."""
```

### 4.2. `config.py`

Контракт env (читается при каждом вызове, `.env` — только если процесс молчит, как в `db/config.py`):

| Переменная | Дефолт | Смысл |
|---|---|---|
| `TINVEST_CLICKHOUSE_HOST` | — | пусто → `clickhouse_settings()` вернёт `None`, запись отключена |
| `TINVEST_CLICKHOUSE_PORT` | `8123` | HTTP-порт |
| `TINVEST_CLICKHOUSE_USER` | `default` | пользователь |
| `TINVEST_CLICKHOUSE_PASSWORD` | `""` | пароль, **не** попадает в `repr`/логи |
| `TINVEST_CLICKHOUSE_DB` | `tinvest` | база; валидируется `^[A-Za-z_][A-Za-z0-9_]*$` |
| `TINVEST_CLICKHOUSE_SECURE` | `0` | `1` → HTTPS (для внешнего сервера) |
| `TINVEST_CLICKHOUSE_REQUIRED` | `0` | `1` → ошибка публикации роняет прогон |
| `TINVEST_CLICKHOUSE_CONNECT_TIMEOUT` | `5` | секунды |
| `TINVEST_CLICKHOUSE_READ_TIMEOUT` | `30` | секунды, send/receive |

```python
@dataclass(frozen=True)
class ClickHouseSettings:
    host: str
    port: int = 8123
    user: str = "default"
    password: str = field(default="", repr=False)
    database: str = "tinvest"
    secure: bool = False
    required: bool = False
    connect_timeout: float = 5.0
    send_receive_timeout: float = 30.0

    def __repr__(self) -> str:
        return (
            f"ClickHouseSettings(host={self.host!r}, port={self.port}, "
            f"user={self.user!r}, password=***, database={self.database!r}, "
            f"secure={self.secure}, required={self.required})"
        )

    @property
    def endpoint(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def describe(self) -> str:
        """One log-safe line: endpoint, database and user, never the password."""
        return f"{self.endpoint}/{self.database} as {self.user}"


def clickhouse_settings() -> ClickHouseSettings | None:
    """Return the configured settings, or None when the store is disabled."""
```

Правила парсинга: булевы значения — строго `{0,1,true,false,yes,no,on,off}` иначе `ValueError`; порт и таймауты — `> 0`; пустой `TINVEST_CLICKHOUSE_DB` → дефолт.

### 4.3. `client.py` — bootstrap и жизненный цикл

```python
_client: Any | None = None
_lock = threading.Lock()


def is_enabled() -> bool:
    return clickhouse_settings() is not None


def get_client(settings: ClickHouseSettings | None = None) -> Any:
    """Return a ClickHouse client, creating the database on first use.

    ``settings=None`` uses the environment and caches one client per process.
    Explicit settings (tests, CLI overrides) are never cached.
    """


def reset_client() -> None:
    """Close and forget the cached client; the next call reconnects."""


def ping(settings: ClickHouseSettings | None = None) -> bool:
    """``SELECT 1`` — used by the CLI and by manual smoke checks."""
```

Bootstrap-последовательность (ровно в этом порядке):

1. `settings = clickhouse_settings()`; `None` → `ClickHouseDisabled`.
2. Коннект **без** `database` (серверный `default`): `get_client(host=…, port=…, username=…, password=…, database="", …)`.
3. `command("CREATE DATABASE IF NOT EXISTS `{db}`")` — имя уже провалидировано.
4. `close()` bootstrap-клиента.
5. Коннект с `database=settings.database`; при использовании env — кэшируется в `_client`.
6. Любое исключение драйвера заворачивается в `ClickHouseUnavailable` с `endpoint` (без пароля).

`clickhouse_connect` импортируется **внутри** `_connect()`:

```python
def _connect(settings: ClickHouseSettings, *, database: str) -> Any:
    try:
        import clickhouse_connect

        return clickhouse_connect.get_client(
            host=settings.host,
            port=settings.port,
            username=settings.user,
            password=settings.password,
            database=database,
            secure=settings.secure,
            connect_timeout=int(settings.connect_timeout),
            send_receive_timeout=int(settings.send_receive_timeout),
        )
    except Exception as exc:  # noqa: BLE001 — the driver raises many types
        raise ClickHouseUnavailable(
            f"ClickHouse is unreachable at {settings.endpoint}: {exc}"
        ) from exc
```

`reset_client()` вызывается публикатором при `ClickHouseUnavailable`, чтобы следующий прогон не унаследовал мёртвый коннект.

### 4.4. `migrate.py` — идемпотентные миграции без локов

```python
def applied_versions(client: Any) -> set[str]:
    rows = client.query("SELECT DISTINCT version FROM ch_schema_migrations").result_rows
    return {str(row[0]) for row in rows}


def ensure_schema(client: Any) -> list[str]:
    """Create the migrations table and apply every pending version.

    ClickHouse has no advisory locks, so two processes can enter this function
    at the same time. Every DDL statement is ``IF NOT EXISTS`` and the applied
    version lives in a ``ReplacingMergeTree``, so a concurrent duplicate insert
    collapses on merge; reads use ``SELECT DISTINCT`` and are correct even
    before the merge. This is weaker than the PostgreSQL advisory lock, but a
    duplicate migration is a no-op here, not a corruption.
    """
    client.command(MIGRATIONS_TABLE)
    known = applied_versions(client)
    applied: list[str] = []
    for version, statements in CH_MIGRATIONS:
        if version in known:
            continue
        for statement in statements:
            client.command(statement)
        client.insert("ch_schema_migrations", [[version]], column_names=["version"])
        logger.info("Applied ClickHouse migration %s", version)
        applied.append(version)
    return applied
```

Правила, которые нельзя нарушать при правках `schema.py`:

- `MIGRATIONS_TABLE` создаётся **до** чтения версий и не входит в `CH_MIGRATIONS`;
- каждый оператор — отдельный `client.command(...)`; мультизапросы ClickHouse не любит;
- опубликованная версия не редактируется — только новая запись в конце кортежа;
- `ensure_schema` не мемоизируется: публикация — не горячий путь, а один лишний `SELECT DISTINCT` дешевле риска пропустить новую миграцию после рестарта.

### 4.5. `identity.py` — `sample_id`

```python
CONTENT_SCHEMA = 1

_PANEL_COLUMNS = (
    "ticker", "time", "open", "high", "low", "close",
    "volume", "lot", "sector", "share_type", "log_return",
)
_MARKET_COLUMNS = ("time", "market_return", "n_names")


def sample_content_id(bundle: SampleBundle) -> str:
    """Content identity of a sample: panel + market + schema version.

    Structural identity (``sample_meta``) is not enough for idempotency: it
    ignores ``return_jump`` and cannot see corrected historical prices. This
    hash covers the actual bytes the analytics will consume, so republishing
    a genuinely different sample is never skipped.
    """
```

Алгоритм:

1. `panel.sort_values(["ticker", "time"], kind="stable")`, `market.sort_values("time")`, `reset_index(drop=True)`.
2. Колонки — строго в порядке констант; `time` → UTC → naive (`pd.to_datetime(..., utc=True).dt.tz_convert("UTC").dt.tz_localize(None)`) — одинаковая ось времени независимо от входного tz.
3. `object`-колонки → `astype(str)`.
4. `pd.util.hash_pandas_object(frame, index=False).to_numpy("uint64").tobytes()` в общий `sha256`.
5. Префикс домена `b"tinvest-sample-v1\0"` и `CONTENT_SCHEMA` — чтобы смена алгоритма не порождала тихих коллизий.

Результат: `f"sha256:{digest.hexdigest()[:32]}"`. Стоимость на 60–80k строк — десятки миллисекунд, один раз на сборку сэмпла.

`return_jump` в хеш **не входит**: если фильтр изменился, но ни один доход не был отброшен, данные идентичны и публикацию пропускать правильно. Параметр хранится в реестре как метаданные.

### 4.6. `publish.py`

```python
def publish_sample(
    bundle: SampleBundle,
    *,
    return_jump: float | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Publish one sample snapshot to ClickHouse.

    Returns run artifacts (``[]`` when the store is disabled or the sample is
    already published). Raises ``ClickHouseError`` on a real failure; the
    caller decides the run policy.
    """
```

Порядок:

1. `settings = clickhouse_settings()`; `None` → `logger.debug` и `[]`.
2. `panel = pd.DataFrame(bundle.panel)`; пустая панель → `logger.info` и `[]`.
3. `sample_id = sample_content_id(bundle)`; `meta = sample_meta(bundle)`.
4. `client = get_client()` (может бросить `ClickHouseUnavailable`).
5. `ensure_schema(client)`.
6. `force=False` и `is_published(sample_id)` → `logger.info("Sample %s already published", …)` и `[]`.
7. `check_cancel()`; `client.insert_df("panel_daily", _panel_rows(...))`.
8. `check_cancel()`; `client.insert_df("market_daily", _market_rows(...))`.
9. `_register_publication(...)` — **последним**.
10. Вернуть три артефакта.

Обработка ошибок: `RunCancelled` и `ClickHouseError` пробрасываются как есть; прочие исключения заворачиваются в `ClickHouseStoreError`; при `ClickHouseUnavailable` — `reset_client()`.

Нормализация строк:

```python
def _panel_rows(panel: pd.DataFrame, *, sample_id: str) -> pd.DataFrame:
    frame = panel.loc[:, list(_PANEL_COLUMNS)].copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    returns = frame["log_return"].astype("float64")
    frame["log_return"] = returns.where(np.isfinite(returns), None).astype(object)
    _require_finite(frame, ("open", "high", "low", "close"))
    frame["volume"] = frame["volume"].astype("int64")
    frame["lot"] = frame["lot"].astype("int32")
    for column in ("ticker", "sector", "share_type"):
        frame[column] = frame[column].astype(str)
    frame.insert(0, "sample_id", sample_id)
    return frame
```

`where(np.isfinite(...), None).astype(object)` — обязательный приём: без object-dtype драйвер запишет `NaN` в `Nullable(Float64)` как **NaN** (не NULL), и `avg()`/`quantile()` в SQL отравятся. `_require_finite` бросает `ClickHouseStoreError` на нефинитные OHLCV — это ошибка данных, а не повод для NULL.

`_market_rows`: `time` → UTC, `market_return` → `float64`, `n_names` → `int32`, `sample_id` первой колонкой. Если панель непустая, а `market` пуст (`equal_weight_market` не набрал 80% покрытия), вставка `market_daily` **пропускается**, артефакт пишется с `rows: 0`, реестр — как обычно: пустой `insert_df` в `clickhouse-connect` лучше не отдавать.

`_register_publication` вставляет одну строку:

```python
client.insert(
    "sample_publications",
    [[
        sample_id,
        str(meta["fingerprint"]),
        float(return_jump if return_jump is not None else bundle.key.return_jump),
        int(meta["n_tickers"]),
        int(meta["n_rows"]),
        _parse_utc(meta["start"]),
        _parse_utc(meta["end"]),
        CONTENT_SCHEMA,
        f"{socket.gethostname()}:{os.getpid()}",
    ]],
    column_names=[
        "sample_id", "sample_fingerprint", "return_jump", "n_tickers",
        "n_rows", "panel_start", "panel_end", "content_schema", "published_by",
    ],
)
```

Артефакты (в `run.json` / `runs.artifacts`):

```json
[
  {"kind": "clickhouse", "table": "panel_daily", "rows": 81234,
   "sample_id": "sha256:…", "status": "written"},
  {"kind": "clickhouse", "table": "market_daily", "rows": 987,
   "sample_id": "sha256:…", "status": "written"},
  {"kind": "clickhouse", "table": "sample_publications", "rows": 1,
   "sample_id": "sha256:…", "status": "written"}
]
```

### 4.7. `reader.py`

```python
def resolve_active_sample(*, client: Any | None = None) -> str | None: ...
def is_published(sample_id: str, *, client: Any | None = None) -> bool: ...
def read_publications(*, client: Any | None = None) -> pd.DataFrame: ...

def read_panel(
    *,
    sample_id: str | None = None,
    tickers: Sequence[str] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    client: Any | None = None,
) -> PanelFrame: ...

def read_market(
    *,
    sample_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    client: Any | None = None,
) -> MarketFrame: ...

def count_rows(
    *, sample_id: str | None = None, client: Any | None = None
) -> dict[str, int]: ...
```

Семантика:

| Аргумент | Поведение |
|---|---|
| `sample_id=None` | Резолвится активный (`max(published_at)`); реестр пуст → `PanelFrame.blank()` / `MarketFrame.blank()` |
| `sample_id` задан явно, но отсутствует в реестре | `SampleNotFound` (опечатка не должна выглядеть как пустая панель) |
| `tickers=[]` | Пустой типизированный фрейм без запроса |
| `start` / `end` | Включительно; `DateTime64(3)`, tz-aware или naive (naive трактуется как UTC) |
| Стор выключен (`TINVEST_CLICKHOUSE_HOST` пуст) | `ClickHouseDisabled` — явное чтение не должно молча возвращать пустую панель |

SQL (параметризованный, без конкатенации значений):

```sql
SELECT ticker, time, open, high, low, close, volume, lot,
       sector, share_type, log_return
FROM panel_daily FINAL
WHERE sample_id = {sid:String}
  AND time >= {start:DateTime64(3)}      -- только если start задан
  AND time <= {end:DateTime64(3)}        -- только если end задан
  AND ticker IN {tickers:Array(String)}  -- только если tickers задан
ORDER BY ticker, time
```

Возврат — **строго** `PanelFrame.build(...)` / `MarketFrame.build(...)`:

```python
frame["time"] = pd.to_datetime(frame["time"], utc=True)
frame["log_return"] = frame["log_return"].astype("float64")   # NULL -> NaN
frame["volume"] = frame["volume"].astype("int64")
frame["lot"] = frame["lot"].astype("int64")
```

`NULL → NaN` для `log_return` — обратная операция к `NaN → NULL` из публикатора; `int64` для `volume`/`lot` — требование `TypedFrame._check_column`. Строковые колонки приводятся к `str` (драйвер может вернуть `str` и так, но контракт должен быть явным).

`count_rows` — один запрос; если активного сэмпла нет, возвращает `{"panel": 0, "market": 0}` без обращения к таблицам.

Зависимости модулей: `publish.py` может импортировать `reader.is_published`, но **не наоборот** — `reader.py` не должен знать о публикаторе, иначе появится цикл `publish ↔ reader`.

```sql
SELECT
  (SELECT count() FROM panel_daily  FINAL WHERE sample_id = {sid:String}) AS panel_rows,
  (SELECT count() FROM market_daily FINAL WHERE sample_id = {sid:String}) AS market_rows
```

## 5. Интеграция

### 5.1. Раннер: колбэк `on_sample` (без знания о хранилище)

`execution/runner.py` получает один необязательный параметр:

```python
def run_experiment(
    *,
    experiment: str,
    token: str,
    params: dict[str, Any],
    sample: dict[str, Any] | None,
    on_phase: Callable[[str], None] | None = None,
    cancel: CancelToken | None = None,
    on_sample: Callable[[SampleBundle], None] | None = None,
) -> dict[str, Any]:
```

В `_execute()` сразу после `bundle = sample_cache.get_or_build(...)` и `check_cancel()`:

```python
    if on_sample is not None:
        on_sample(bundle)
```

Контракт: вызывается ровно один раз за прогон, до аналитики, не мутирует bundle; исключения пробрасываются. Раннер по-прежнему не импортирует ни `tinvest.clickhouse`, ни env-переменные.

Проводка `_execute(on_sample=…)` — обычная передача параметра, без магии.

### 5.2. Декоратор `with_analytics_store`

```python
# tinvest/clickhouse/wiring.py
RunnerFn = Callable[..., dict[str, Any]]


def with_analytics_store(runner: RunnerFn) -> RunnerFn:
    """Wrap a runner so each built sample is published to ClickHouse.

    No connection is made here: the decorator only registers a callback; the
    actual decision happens inside the runner thread, after the sample is built.
    """
```

Реализация:

```python
    def wrapped(
        *,
        experiment: str,
        token: str,
        params: dict[str, Any],
        sample: dict[str, Any] | None,
        on_phase: Callable[[str], None] | None = None,
        cancel: CancelToken | None = None,
        on_artifact: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        artifacts: list[dict[str, Any]] = []

        def record(artifact: dict[str, Any]) -> None:
            artifacts.append(artifact)
            if on_artifact is not None:
                on_artifact(artifact)

        def on_sample(bundle: SampleBundle) -> None:
            try:
                for artifact in publish_sample(bundle):
                    record(artifact)
            except ClickHouseError as exc:
                logger.exception("ClickHouse publication failed")
                record({"kind": "clickhouse", "status": "error",
                        "error": str(exc)[:500]})
                settings = clickhouse_settings()
                if settings is not None and settings.required:
                    raise

        result = runner(
            experiment=experiment, token=token, params=params,
            sample=sample, on_phase=on_phase, cancel=cancel, on_sample=on_sample,
        )
        if artifacts:
            result.setdefault("artifacts", []).extend(artifacts)
        return result
```

Тонкость: **не** использовать `functools.wraps` без оговорок. `wraps` выставляет `__wrapped__`, и `inspect.signature(wrapped)` начнёт возвращать сигнатуру внутреннего раннера — без `on_artifact`. `RunService._invoke_runner` тогда выкинет `on_artifact`, и артефакты при отмене пропадут. Достаточно скопировать `__name__` / `__qualname__` / `__doc__` вручную, оставив реальную сигнатуру `wrapped`.

Политика ошибок:

| Ситуация | Поведение |
|---|---|
| Хост не задан | `publish_sample` → `[]`, ни артефакта, ни ошибки, `debug`-лог |
| Уже опубликовано | `[]`, `info`-лог; в `run.json` ничего не добавляется |
| Сервер недоступен / DDL / вставка | `logger.exception`, артефакт `status=error`, клиент сброшен, прогон продолжается |
| `TINVEST_CLICKHOUSE_REQUIRED=1` | та же ошибка пробрасывается → прогон `error` **до** аналитики |
| Отмена во время публикации | `RunCancelled` не заворачивается, сервис помечает `canceled`; частичный снапшот чинится следующей публикацией |

### 5.3. `RunService`: артефакты в реальном времени

`tinvest/runs/service.py`:

1. `_invoke_runner` перестаёт быть «всё или ничего» для опциональных колбэков:

```python
_OPTIONAL_KWARGS = ("cancel", "on_artifact")

def _invoke_runner(runner: RunnerFn, **kwargs: Any) -> dict[str, Any]:
    try:
        parameters = inspect.signature(runner).parameters
    except (TypeError, ValueError):
        return runner(**kwargs)
    accepts_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    if not accepts_kwargs:
        for name in _OPTIONAL_KWARGS:
            if name not in parameters:
                kwargs.pop(name, None)
    return runner(**kwargs)
```

2. `_execute` передаёт колбэк:

```python
result = _invoke_runner(
    runner,
    experiment=experiment, token=token, params=params, sample=sample,
    cancel=cancel,
    on_phase=lambda phase: self._set_status(run_id, phase),
    on_artifact=lambda artifact: self._append_artifact(run_id, artifact),
)
```

3. Новый метод:

```python
def _append_artifact(self, run_id: str, artifact: dict[str, Any]) -> None:
    """Persist an artifact as soon as it exists, even if the run later fails."""
    with self._lock:
        run = self._cache.get(run_id)
        if run is None:
            return
        run.artifacts = [*(run.artifacts or []), dict(artifact)]
        run.updated_at = utc_now()
        self._persist(run)
```

4. `_finish` (одна строка, обратно совместимо; внутри уже существующего `with self._lock`):

```python
reported = list(result.get("artifacts") or [])
run.artifacts = reported or list(run.artifacts or [])
```

Так артефакты живут в истории и при `done`, и при `canceled`/`error`, а раннеры, которые ничего не сообщают, сохраняют прежнее `[]`.

### 5.4. Точки проводки

`tinvest/api/runs.py`:

```python
from tinvest.clickhouse.wiring import with_analytics_store
from tinvest.execution import run_experiment

run_manager = RunService(
    store=build_run_store(),
    runner=with_analytics_store(run_experiment),
)
```

`tinvest/tui/cli.py`:

```python
    runners = {"demo": demo_run_experiment}
    if not demo:
        from tinvest.clickhouse.wiring import with_analytics_store
        from tinvest.execution import run_experiment

        runners["live"] = with_analytics_store(run_experiment)
```

Демо-раннер не оборачивается никогда: `--demo` не должен ни читать env, ни трогать сеть. Существующие тесты не ломаются: `test_tui_cli.py` проверяет только ключи `_runners`, `test_api_app.py` собирает свой `RunService`.

## 6. Compose и env

### 6.1. Сервис

```yaml
  clickhouse:
    # LTS-ветка; при реализации запинить конкретный патч после
    # docker manifest inspect (25.8 — LTS, см. release call 2025-08-28).
    image: clickhouse/clickhouse-server:25.8-alpine
    restart: unless-stopped
    environment:
      CLICKHOUSE_DB: ${TINVEST_CLICKHOUSE_DB:-tinvest}
      CLICKHOUSE_USER: ${TINVEST_CLICKHOUSE_USER:-tinvest}
      CLICKHOUSE_PASSWORD: ${TINVEST_CLICKHOUSE_PASSWORD:-tinvest}
      CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT: 1
    healthcheck:
      # clickhouse-client есть в образе всегда; wget в alpine — busybox,
      # его --spider не гарантирован.
      test:
        - CMD-SHELL
        - >-
          clickhouse-client --user "$${CLICKHOUSE_USER}"
          --password "$${CLICKHOUSE_PASSWORD}" --query "SELECT 1" >/dev/null
      interval: 5s
      timeout: 5s
      retries: 20
    volumes:
      - clickhouse_data:/var/lib/clickhouse
    # Порт наружу нужен только для локальной разработки (DBeaver,
    # clickhouse-client с хоста). Для продакшена не публиковать.
    # ports:
    #   - "${TINVEST_CLICKHOUSE_HTTP_PORT:-8123}:8123"
```

### 6.2. Backend

```yaml
    environment:
      # ... существующее ...
      # Дефис, а не :-: явная пустая переменная должна ВЫКЛЮЧАТЬ запись.
      TINVEST_CLICKHOUSE_HOST: ${TINVEST_CLICKHOUSE_HOST-clickhouse}
      TINVEST_CLICKHOUSE_PORT: "8123"
      TINVEST_CLICKHOUSE_DB: ${TINVEST_CLICKHOUSE_DB:-tinvest}
      TINVEST_CLICKHOUSE_USER: ${TINVEST_CLICKHOUSE_USER:-tinvest}
      TINVEST_CLICKHOUSE_PASSWORD: ${TINVEST_CLICKHOUSE_PASSWORD:-tinvest}
```

`depends_on` для `clickhouse` **не добавляется**. Backend стартует и работает без него; клиент ленивый, ошибка публикации обрабатывается политикой §5.2. Acceptance «`docker compose up` поднимает ClickHouse» обеспечивается сервисом и healthcheck, а не порядком старта.

Том: `clickhouse_data:` в корневой `volumes:` рядом с `pgdata`.

### 6.3. `.env.example`

Корневой:

```dotenv
# Параметры ClickHouse для docker compose (аналитическое хранилище).
# Пустой TINVEST_CLICKHOUSE_HOST отключает запись, не ломая стек:
# TINVEST_CLICKHOUSE_HOST=
TINVEST_CLICKHOUSE_DB=tinvest
TINVEST_CLICKHOUSE_USER=tinvest
TINVEST_CLICKHOUSE_PASSWORD=change_me

# HTTP-порт на хосте нужен только для локальной разработки.
# TINVEST_CLICKHOUSE_HTTP_PORT=8123
```

`src/backend/.env.example`:

```dotenv
# Аналитическое хранилище ClickHouse (опционально).
# НЕ задан TINVEST_CLICKHOUSE_HOST -> публикация сэмплов отключена,
# приложение и тесты работают как раньше.
# TINVEST_CLICKHOUSE_HOST=localhost
# TINVEST_CLICKHOUSE_PORT=8123
# TINVEST_CLICKHOUSE_DB=tinvest
# TINVEST_CLICKHOUSE_USER=tinvest
# TINVEST_CLICKHOUSE_PASSWORD=change_me
# 1 -> ошибка публикации роняет прогон; 0 (по умолчанию) -> только лог.
# TINVEST_CLICKHOUSE_REQUIRED=0
```

### 6.4. Зависимость

`src/backend/pyproject.toml`:

```toml
dependencies = [
    # ...
    "clickhouse-connect>=0.8",
]

[tool.pytest.ini_options]
markers = [
    "postgres: integration tests requiring a PostgreSQL database",
    "clickhouse: integration tests requiring a ClickHouse server",
]
```

`Dockerfile` **не меняется**: `clickhouse-connect` — чистый Python/wheel без системных библиотек, `uv sync --frozen` подхватит его после `uv lock`. Нативный порт 9000 не нужен: клиент ходит по HTTP 8123.

## 7. Backfill: `python -m tinvest.clickhouse.import_parquet`

Ручная команда, никогда не побочный эффект старта (по образцу `runs/pg_import.py`).

```
--data-dir PATH            корень данных (по умолчанию project_root())
--return-jump FLOAT        фильтр, с которым собрана панель (0.5)
--host / --port / --user / --password / --database
                           переопределяют env
--dry-run                  показать sample_id, n_rows и ничего не писать
--verify                   после записи сверить count_rows с len(panel)/len(market)
--force                    перезаписать уже опубликованный sample_id
```

Поведение:

1. `load_panel(root, return_jump=args.return_jump)` — без сети; читает `universe.parquet` и паркеты (побочный эффект: перезаписывает `data/processed/dropped_returns.csv`, это ожидаемо для CLI).
2. `equal_weight_market(panel)`; `SampleBundle(key=SampleKey(0, 0, 0, args.return_jump, False), universe=read_universe(root), panel=…, market=…)`.
3. `sample_id = sample_content_id(bundle)`; печать `sample_id`, `len(panel)`, `len(market)` (это же делает `--dry-run`, без сети).
4. `publish_sample(bundle, return_jump=args.return_jump, force=args.force)`.
5. `--verify` → `count_rows(sample_id)` и сравнение с `len(panel)`/`len(market)`; несовпадение → exit code 1.

Идемпотентность «бесплатная»: тот же контент → тот же `sample_id` → `early-exit`. `--force` нужен только для ручного перезалива (например, после ручной чистки).

## 8. Тесты

### 8.1. Герметичность

`tests/conftest.py`: в autouse-фикстуру добавить удаление `TINVEST_CLICKHOUSE_*` и патч `load_dotenv` для нового модуля:

```python
    for name in ("TINVEST_CLICKHOUSE_HOST", "TINVEST_CLICKHOUSE_PORT",
                 "TINVEST_CLICKHOUSE_USER", "TINVEST_CLICKHOUSE_PASSWORD",
                 "TINVEST_CLICKHOUSE_DB", "TINVEST_CLICKHOUSE_SECURE",
                 "TINVEST_CLICKHOUSE_REQUIRED"):
        monkeypatch.delenv(name, raising=False)
    for module in ("tinvest.db.config", "tinvest.runs.store",
                   "tinvest.tui.cli", "tinvest.clickhouse.config"):
        monkeypatch.setattr(f"{module}.load_dotenv", lambda *args, **kwargs: None)
```

Плюс subprocess-тест на инвариант «импорт без драйвера»:

```python
subprocess.run([sys.executable, "-c",
    "import sys, tinvest.clickhouse.publish; "
    "assert 'clickhouse_connect' not in sys.modules"], check=True)
```

### 8.2. Юнит (без сервера)

| Модуль | Проверки |
|---|---|
| `config` | нет хоста → `None`; дефолты; невалидный порт/флаг/имя БД → `ValueError`; `repr` и `describe()` не содержат пароль; `.env` не читается, если процесс задал env |
| `identity` | стабильность при перестановке строк и смене индекса; изменение `close` меняет id; изменение `log_return` меняет id; одинаковые панель+рынок → одинаковый id |
| `publish` (disabled) | `[]`, драйвер не импортирован, реестр не трогается |
| `publish` нормализация | `NaN → None` (object-dtype), `time` tz-aware UTC, `volume/lot` int, нефинитный OHLCV → `ClickHouseStoreError` |
| `schema` | DDL содержит `ReplacingMergeTree`, `sample_id` первым в `ORDER BY`, партицию по `Europe/Moscow`, `Nullable(Float64)` только у `log_return` |
| `reader` конверсия | `None → NaN`, `int32 → int64`, `PanelFrame.build` проходит, `MarketFrame.build` проходит |
| `wiring` | disabled → артефактов нет, ошибки нет; ошибка → `status=error` и прогон продолжается; `REQUIRED=1` → исключение; раннер получает `on_sample` |
| `RunService` | `on_artifact` пишет артефакт сразу; при `RunCancelled` артефакт остаётся; `_finish` не теряет артефакты; старый раннер без `on_artifact` работает |

### 8.3. Интеграционные (`-m clickhouse`)

Env: `TINVEST_TEST_CLICKHOUSE_HOST/PORT/USER/PASSWORD/DB` (по умолчанию `tinvest_test`); нет хоста → `pytest.skip`. Фикстура ставит env через `monkeypatch`, вызывает `reset_client()` до и после.

| Тест | Ожидание |
|---|---|
| `ensure_schema` дважды | вторая версия не применяется, `applied_versions` без дублей |
| publish → `read_panel` | строки, dtypes, UTC, `log_return` NaN там же, где был |
| publish дважды | `count_rows` не растёт; в реестре один `sample_id` |
| publish изменённой панели | новый `sample_id`, старый читается, активный — новый |
| `read_panel(sample_id="sha256:нет")` | `SampleNotFound` |
| `tickers`/`start`/`end` | фильтры режут ровно ожидаемое |
| `--verify` | count совпадает с `len(panel)`/`len(market)` |
| частичная публикация | падение после panel → повторный publish даёт правильные counts |

## 9. README backend

Добавить раздел «Хранение аналитических данных (ClickHouse)»:

- таблица слоёв: `runs` (PG/файлы) — метаданные; `panel_daily`/`market_daily` — снапшоты панели; parquet — источник сборки;
- переменные окружения и правило «нет хоста → отключено»;
- что такое `sample_id` и `sample_publications`, почему снапшоты не удаляются;
- пример запроса активного среза:

```sql
SELECT ticker, count() AS days
FROM panel_daily FINAL
WHERE sample_id = (
    SELECT sample_id FROM sample_publications FINAL
    ORDER BY published_at DESC, sample_id DESC LIMIT 1
)
GROUP BY ticker ORDER BY ticker LIMIT 10;
```

- почему `FINAL` (дедуп до мержа) и почему запросы через `reader.py` обязательны;
- backfill и `--force`;
- предупреждение: `ALTER TABLE … DELETE` — ручная операция, автоматической чистки старых снапшотов в v1 нет.

Корневой `README.md`: в разделе «Хранение прогонов» — одна строка про аналитический слой и ссылку на backend-раздел; в таблицу переменных backend добавить `TINVEST_CLICKHOUSE_HOST` (пусто = выключено) и предупреждение, что порт 8123 наружу не публикуется.

## 10. Acceptance

| Критерий | Как обеспечен | Проверка |
|---|---|---|
| `docker compose up` поднимает CH; backend получает адрес | сервис + healthcheck + env; без `depends_on` | `docker compose ps` (healthy); `docker compose exec clickhouse clickhouse-client --user tinvest --password change_me --query "SELECT 1"` (креды обязательны: при заданном `CLICKHOUSE_USER` доступ `default` может быть закрыт) |
| После прогона данные читаются SQL | `on_sample` → `publish_sample` в раннере API/TUI | `POST /api/runs`, затем запрос активного среза из §9 |
| Существующие тесты и режимы file/postgres проходят | ленивость, env-гейт, conftest, `RunStore` не тронут | `uv run pytest` без CH |
| Идемпотентность | `sample_id` + `ReplacingMergeTree` + реестр | повторный прогон не меняет counts |
| Нет регрессии в демо | демо-раннер не оборачивается | `tinvest-tui --demo` |

## 11. Риски и отложенное

- **Рост снапшотов.** Ограничен числом различных содержимых. При сотнях — `ALTER TABLE … DELETE WHERE sample_id NOT IN (…)` в v1.5 или TTL. Сейчас не нужно.
- **Стоимость `sample_content_id`.** Десятки ms на сборку сэмпла (не на каждый прогон). Если станет заметно — кешировать по `id(bundle)` в процессе.
- **Клоки.** `published_at` — серверные; активность определяется по нему, поэтому часы приложения не важны.
- **`FINAL` на реестре.** Таблица крошечная; допустимо.
- **Версия драйвера.** `clickhouse-connect>=0.8`; при реализации сверить сигнатуры `get_client`/`insert_df` с установленной версией и, если нужно, зафиксировать минор.
- **Таймзона naive-дат.** `start`/`end` без tz трактуются как UTC — задокументировать в docstring `reader`.
- **Конкурентная публикация.** API и TUI — разные процессы и могут публиковать один и тот же сэмпл одновременно. Вставки идемпотентны по `(sample_id, ticker, time)`, реестр дедуплицируется `ReplacingMergeTree`; допустимо, но лишние parts возможны.
- **Отложено:** `run_metrics` (фаза 1.5), снапшот universe, чтение панели из CH в `sample_cache` (фаза 3), HTTP-эндпоинты аналитики (фаза 2), retention.

## 12. Порядок реализации и DoD

1. `pyproject.toml`: `clickhouse-connect>=0.8`, маркер `clickhouse`; `uv lock`.
2. `errors.py` → `config.py` → `schema.py` → `migrate.py` → `client.py`.
3. `identity.py` → `publish.py` → `reader.py`.
4. `execution/runner.py`: `on_sample`; `runs/service.py`: `_append_artifact`, `_invoke_runner`, `_finish`.
5. `wiring.py`; проводка в `api/runs.py` и `tui/cli.py`.
6. `docker-compose.yml`, оба `.env.example`.
7. Тесты: conftest, юнит, интеграционные.
8. `import_parquet.py`, README.

DoD:

- `uv run pytest` зелёный без ClickHouse;
- `uv run pytest -m clickhouse` зелёный с `TINVEST_TEST_CLICKHOUSE_*`;
- `docker compose up` → прогон → SQL из §9 возвращает строки;
- повторный прогон того же сэмпла не увеличивает `count()`;
- в `run.json`/PG после прогона есть `artifacts` с `sample_id`;
- при остановленном ClickHouse прогон завершается успешно (без `REQUIRED=1`).
