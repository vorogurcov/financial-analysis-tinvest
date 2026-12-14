# Архитектурный план: ClickHouse как единственный источник истины для рыночных данных

Документ самодостаточен: реализатору не нужно принимать архитектурные решения, только следовать контрактам. Все ссылки на код — из приложенного бандла (`path:lines`). Там, где поведение меняется осознанно, это помечено **Δ** и обосновано.

> **Ревизия 3 (финальная, решения заказчика приняты).**
> * **Один писатель — сервис.** `wiring` только форвардит артефакты; `TINVEST_CLICKHOUSE_REQUIRED` больше ни на что не влияет.
> * **Переход одноразовый, backfill не делаем.** CH стартует пустой, первый live-прогон качает 2 года (730 дней). Импорт из файлов, обратная совместимость с файловым хранилищем, `--verify` и миграция старых данных — **вне скоупа**; возможность разового переноса заложена схемой, но не реализуется (§9.1, D14).
> * Окно сбора — константа `MARKET_HISTORY_DAYS = 730`, параметр `lookback_days` удалён из формы и из `SampleKey`.
> * `class_code` входит в ключ свечей; `SampleKey` получает `as_of`; сборка идёт вне lock; чтения батчем; `moscow_today()` считается один раз; цикл импортов разорван листовым модулем; frontend вычищен из ops.
> * Открытых вопросов нет.

---

## 0. TL;DR и принципы

Вводим **двухуровневую модель** в ClickHouse:

* **Слой 1 — первичные данные (истина, накопительные):** `candles_daily` (сырые свечи по каждому тикеру, ключ `(ticker, class_code, time)`), `universe_catalog` + `universe_builds` (каталоги портфелей), `fetch_errors`, `dropped_returns` (журналы).
* **Слой 2 — производные снапшоты (существующий, не трогаем):** `panel_daily`, `market_daily`, `sample_publications`. Остаются как воспроизводимые материализации для аналитики, но всегда пересобираются из слоя 1.

Принципы:

1. **Доменная логика не переписывается.** `clean_ohlcv`, `_ticker_panel_rows`, `equal_weight_market`, `card_row`, `passes_card_filter`, `select_included`, `median_turnover_rub` импортируются новым кодом как есть → гарантия R5/A5 (те же вычисления на тех же данных).
2. **Legacy-код не редактируется и не поддерживается.** Файловый слой остаётся в репозитории как законсервированная идея и как покрытый тестами код (A4), но в рабочем пути не участвует и обратной совместимости не обещает.
3. **Никакого dual-backend переключателя.** Соблазн `TINVEST_MARKET_STORE=file|clickhouse` отвергаем: мёртвый переключатель = дрейф двух путей и нарушение R2/R4. Откат — git revert; рыночные данные при этом не страдают, CH наполняется заново одним прогоном.
4. **Write → read-back.** Аналитика live-прогона работает на фреймах, *прочитанных обратно из ClickHouse*, а не на in-memory промежуточных. Это делает A3 буквально истинным и ловит любой дрейф типов.
5. **CH обязателен для live, опционален для demo/тестов.** Проверка ленивая (при сборке сэмпла), не на импорте — герметичность сюиты сохраняется. Отсутствие CH — **ошибка с текстом**, а не пустой результат.
6. **Окно сбора — константа, а не пользовательский параметр.** `MARKET_HISTORY_DAYS = 730` (2 года) — минимальное окно скачивания истории; панель и оценки читают всё накопленное. `lookback_days` удаляется из формы: после перехода он перестал бы влиять на что-либо.
7. **Сборка — вне кэш-лока.** Lock защищает только словарь кэша, не сеть и не ClickHouse.
8. **Один писатель снапшота — сервис.** Runner и его декоратор аналитику и публикацию не пишут и не переигрывают.

---

## 1. Решения по открытым вопросам и ключевые ADR

| # | Вопрос | Решение | Обоснование |
|---|---|---|---|
| Q1 | входят ли `universe.parquet`, `dropped_returns.csv`, `fetch_errors.csv` | **Да, все три** переезжают в CH (`universe_catalog`/`universe_builds`, `dropped_returns`, `fetch_errors`) | Это рыночные данные и журналы их сбора; «ВСЕ данные» = всё, что сейчас в `data/processed` |
| Q2 | опциональность CH | **Обязателен для live.** Пустой `TINVEST_CLICKHOUSE_HOST` → live-прогон падает с понятной ошибкой, `/api/tickers` отдаёт **503 с текстом** (никогда не `[]`). Demo TUI и юнит-тесты работают без CH; процесс поднимается, ошибку получает любое live-действие | Единственный источник истины не может быть опциональным. `[]` вместо ошибки маскирует мисконфигурацию под «нет инструментов». Ленивая проверка сохраняет герметичные тесты (`conftest.py` глушит env) |
| Q3 | backfill существующих файлов | **Не делаем.** CH стартует пустой; первый live-прогон качает 730 дней по портфелю. Импорт из файлов, `mtime`-приоритеты и `--verify` — вне скоупа перехода. Если позже понадобится разовый перенос — §9.1, схема для него уже готова (D14) | Проект локальный, нигде не запущен, старые данные не являются истиной. Поддержка импорта — это второй путь и лишний код на один запуск |
| Q4 | сырые vs очищенные свечи | **Храним сырые** (до `clean_ohlcv`), как их вернул API. Очистка — детерминированная функция на чтении | Полнота «всех данных»; `clean_ohlcv` зависит от `today` и может меняться; очищенный срез уже зафиксирован в `panel_daily`. Хранить обе версии — избыточное дублирование |
| Q5 | дедуп/ретеншн | Свечи: `ReplacingMergeTree(fetched_at)` по `(ticker, class_code, time)` — накопление + upsert. Каталог/панель: снапшоты по `catalog_id`/`sample_id`. **TTL/ретеншн не вводим** | История — актив; дедуп даёт идемпотентность повторного fetch и refresh-корректировки; снапшоты дают воспроизводимость прогонов |
| Q6 | экстрактор схемы не видит DDL | **Вне скоупа задачи.** Опционально: `python -m tinvest.clickhouse.schema --sql` печатает DDL для внешних инструментов. Отдельная задача коллектору | Не влияет на продукт; DDL в Python-строках — устоявшийся паттерн `migrate.py` |
| Q7 | кто пишет снапшот | **Только сервис.** `wiring` не публикует: он форвардит `bundle.artifacts` в `on_artifact`. `TINVEST_CLICKHOUSE_REQUIRED` становится мёртвым флагом (см. D6) | Два писателя = зависимость идемпотентности от побайтового совпадения хэша до/после read-back; ошибка была бы молчаливой (второй снапшот). Один писатель убирает класс ошибок целиком |

Дополнительные решения (ADR):

* **D1. Панель не вычисляется SQL-вьюхой на лету.** Отвергнуто: ломает `reader.py`/интеграционные тесты, теряет снапшотную воспроизводимость, дорого. Снапшоты `panel_daily` остаются, но собираются **из свечей в CH**, никогда из старого снапшота.
* **D2. Δ Фиксированное окно сбора + докачка хвоста.** `MARKET_HISTORY_DAYS = 730` — константа (2 года, ≈500 торговых дней). Новая бумага: окно `[now − 730, now]`. Существующая: докачка `(max_time, now]` при каждом сборе, `refresh=true` — перезагрузка того же окна 730 дней. **История в CH не удаляется и не сужается**, панель и оценки читают всё накопленное. `lookback_days` удаляется из `SAMPLE_FIELDS` (`catalog.py:36`), из `SampleKey` и из формы TUI. Обоснование: параметр управлял только окном первого скачивания, т.е. после перехода стал бы декоративным; при этом D2 чинит реальный баг файлового мира — `clean_ohlcv(today)` отрезает только *сегодняшний* cutoff (`universe.py:96-99`), поэтому незакрытый бар, записанный вчера, навсегда остаётся в файле «финальным» и попадает в панель. **Δ** осознанное.
* **D3. Δ Degraded top-up.** Сбой докачки при наличии истории в CH → warning + запись в `fetch_errors`, тикер **не исключается**, панель строится на накопленном. Исключение (`fetch_error`) — только когда данных нет вообще. Обоснование: временный сбой сети не должен выкидывать тикер с накопленной историей из панели.
* **D4. Каталог — снапшоты по `catalog_id`, а не один глобальный файл.** Решает задокументированную проблему P1-5 (`universe.py`, docstring `build_universe`): параллельные портфели больше не перетирают друг друга. `included_tickers` = последний билд (поведение «last builder wins» сохраняется для API, но без гонки записи).
* **D5. `catalog_id` — контентный хэш** (аналог `sample_content_id`): повторная сборка идентичного каталога идемпотентна, реестр не растёт мусором.
* **D6. Единственный писатель снапшота — `market_service.build_sample`.** Порядок: `write_dropped_returns` → `publish_sample` → read-back. `wiring.on_sample` только форвардит `bundle.artifacts` через `record` и **не вызывает** `publish_sample`, не читает `clickhouse_settings` и ничего не решает про `required`. `publish_sample`, `reader`, `schema 0001`, `identity.sample_content_id` не меняются. Δ: флаг `TINVEST_CLICKHOUSE_REQUIRED` перестаёт гейтить live-прогон (ошибка CH фатальна по определению — CH обязателен), в docstring `config.py` добавляется пометка «legacy, ignored».
* **D7. Временный parquet каталога в `_run_distribution` устраняется.** `DistributionConfig` получает **обязательное** поле `universe: UniverseFrame`; `universe_path` и `_read_universe_file` удаляются. Δ: `distribution.py` перестаёт читать рыночный файл вообще — это последнее чтение `data/processed` в аналитике (R2). Тесты, конструирующие `DistributionConfig` через путь, обновляются (см. §10.2).
* **D8. `fetch_errors` в CH — append-only журнал**, ничего не удаляется (legacy `unlink` при успехе не воспроизводим — история ошибок ценна). **Δ** осознанное.
* **D9. Разрыв цикла импортов листовым модулем.** `SampleKey`, `SampleBundle`, `sample_meta` переезжают в `tinvest/execution/model.py` (зависимости — только `pandas`/`stdlib`); `execution/sample.py` и `execution/runner.py` оставляют ре-экспорты. Иначе `execution/sample → market/service → clickhouse/publish → execution/sample` даёт `ImportError: partially initialized module` (см. §4.4). Аддитивно, все существующие импорты продолжают работать.
* **D10. `SampleKey.as_of` + сборка вне lock.** `SampleKey` получает `as_of: date = moscow_today()` вместо `lookback_days`; суточный ролловер становится законным cache miss, и D2 («докачиваем хвост при каждом сборе») выполняется в долгоживущем процессе. `get_or_build` проверяет кэш под lock, **строит вне lock**, кладёт результат под lock.
* **D11. `class_code` входит в ключ свечей; `figi` — колонка провенанса.** `ORDER BY (ticker, class_code, time)`. Добавить колонку в ключ `ReplacingMergeTree` потом — это пересоздание таблицы с переносом истории, а не `ALTER`; сейчас это одна строка DDL. Чтения по умолчанию фильтруют `class_code = 'TQBR'` (константа `DEFAULT_CLASS_CODE`), так что текущая семантика не меняется, а бумага с тем же тикером на другой площадке не смешивается с TQBR.
* **D12. Guard-тест сверяет модуль-источник, а не имя.** Запрет «`included_tickers` из `tinvest.research.universe`» разрешает `included_tickers` из `tinvest.clickhouse.catalog`. Сравнение точное (модуль + имя), не подстрочное: `read_candles_daily` не должен ловиться на `read_candles`.
* **D13. Удалить остатки frontend.** Сервис `frontend` в `docker-compose.yml:86-92` ссылается на удалённый `src/frontend` (коммит `edba3b0`), из-за чего `docker compose up` сейчас не собирается. Удаляем сервис, frontend-разделы `README.md` и упоминания в `.env.example`.
* **D14. Провенанс и возможность разового переноса заложены, но не реализуются.** `candles_daily.source` (`'api'` по умолчанию) и переопределяемый `fetched_at` в `write_candles_daily` остаются в контракте: если заказчик позже попросит разово залить файловую историю, это делается отдельной одноразовой командой по §9.1 без миграции схемы и без второго постоянного пути.

---

## 2. Целевая модель данных

```
T-Invest API ──fetch──▶ market/ingest ──insert──▶ candles_daily        (СЛОЙ 1: истина)
             ──shares──▶ market/service ─insert─▶ universe_catalog + universe_builds
                                                fetch_errors
                          │
                          ▼ read candles (FINAL, весь накопленный диапазон) → clean_ohlcv → _ticker_panel_rows
                          │
                          ├─insert──▶ dropped_returns (sample_id)       (СЛОЙ 1: журнал)
                          ▼
                   publish_sample (существующий) ─▶ panel_daily, market_daily,
                                                    sample_publications (СЛОЙ 2: снапшот)
                          │
                          ▼ read-back (reader.read_panel / read_market)
                   SampleBundle ──▶ аналитика (без изменений)
```

### 2.1 Миграция `0002_market_source` (append-only в `schema.py`)

`0001_initial` не редактируем. Добавляем один кортеж `("0002_market_source", (...))` с пятью DDL:

```sql
CREATE TABLE IF NOT EXISTS candles_daily
(
    ticker      LowCardinality(String),
    class_code  LowCardinality(String) DEFAULT 'TQBR',
    figi        String DEFAULT '',
    time        DateTime64(3, 'UTC'),
    open        Float64,
    high        Float64,
    low         Float64,
    close       Float64,
    volume      Int64,
    source      LowCardinality(String) DEFAULT 'api',   -- api | backfill (разовый перенос, §9.1)
    fetched_at  DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(fetched_at)
PARTITION BY toYYYYMM(toTimeZone(time, 'Europe/Moscow'))
ORDER BY (ticker, class_code, time)
```

```sql
CREATE TABLE IF NOT EXISTS universe_catalog
(
    catalog_id         String,
    ticker             LowCardinality(String),
    figi               String,
    name               String,
    class_code         LowCardinality(String),
    currency           LowCardinality(String),
    country_of_risk    LowCardinality(String),
    lot                Int32,
    sector             LowCardinality(String),
    share_type         LowCardinality(String),
    issue_size         Int64,
    nominal            Float64,
    div_yield_flag     Bool,
    liquidity_flag     Bool,
    short_enabled_flag Bool,
    ipo_date           DateTime64(3, 'UTC'),
    included           Bool,
    exclude_reason     LowCardinality(String),
    inserted_at        DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (catalog_id, ticker)
```

```sql
CREATE TABLE IF NOT EXISTS universe_builds
(
    catalog_id     String,
    tickers        Array(String),          -- запрошенный портфель
    min_bars       UInt32,
    n_tickers      UInt32,
    n_included     UInt32,
    content_schema UInt8 DEFAULT 1,
    built_by       String DEFAULT '',      -- hostname:pid, как published_by
    built_at       DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(built_at)
ORDER BY catalog_id
```

```sql
CREATE TABLE IF NOT EXISTS fetch_errors
(
    catalog_id  String,
    ticker      LowCardinality(String),
    figi        String,
    stage       LowCardinality(String),    -- initial | topup | refresh
    error       String,
    occurred_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = MergeTree
ORDER BY (catalog_id, ticker, occurred_at)
```

```sql
CREATE TABLE IF NOT EXISTS dropped_returns
(
    sample_id     String,
    ticker        LowCardinality(String),
    time          DateTime64(3, 'UTC'),
    close_prev    Float64,
    close         Float64,
    simple_return Float64,
    reason        LowCardinality(String),
    inserted_at   DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (sample_id, ticker, time)
```

Правила (наследуют стиль `schema.py`):

* `ticker` первый в `ORDER BY` свечей — запросы по тикеру/портфелю читают один диапазон; `class_code` вторым, чтобы TQBR-история не смешивалась с другой площадкой (D11).
* `figi` — провенанс, не ключ: у инструмента figi может смениться при делистинге/релистинге, и ключом он сделал бы историю невоспроизводимой.
* `source` штатно всегда `'api'`; колонка-провенанс оставлена, чтобы разовый перенос файлов (§9.1) не требовал перестройки таблицы, а в SQL было видно происхождение строки (D14).
* Партиции по московскому месяцу — как `panel_daily` (торговая сессия в `Europe/Moscow`).
* `Nullable` нигде в слое 1 не нужен: API отдаёт конечные числа; не-finite OHLCV — **ошибка записи** (переиспользовать паттерн `_require_finite` из `publish.py`).
* Дедуп `ReplacingMergeTree` не мгновенен → **все чтения через `FINAL`** (как существующий `reader.py`).

---

## 3. Сквозные потоки

### 3.1 Live-прогон (API / TUI live / research CLI)

```
RunService.start → with_analytics_store(run_experiment)
  runner._execute → sample_cache.get_or_build(token, key)      # LRU/ключи; key.as_of = moscow_today()
    SampleCache: check под lock → miss → build ВНЕ lock → положить под lock
    → market_service.build_sample(token, key):
      1. clickhouse_settings() is None → ошибка "ClickHouse обязателен: задайте TINVEST_CLICKHOUSE_HOST"
      2. client = get_client(); ensure_schema(client)
      3. today = moscow_today()                                  # ОДИН раз на сборку
      4. _collect_universe(today):
           API shares → cards → portfolio filter
           → per-ticker ingest (см. §5)  [окно 730 дней = 2 года; класс из card]
           → read_candles_bulk(client, tickers)                  # ОДИН запрос на весь портфель
           → clean_ohlcv(today) → select_included → UniverseFrame
           → publish_catalog (upsert, идемпотентно) → read_catalog back
      5. _collect_panel(today):
           read_candles_bulk(client, included_tickers)           # ОДИН запрос
           → clean_ohlcv(today) → _ticker_panel_rows (та же функция) → PanelFrame + dropped
      6. market = equal_weight_market(panel)                     # та же функция
      7. sample_id = sample_content_id(bundle)
         write_dropped_returns(sample_id, dropped)                # ДО registry-маркера
         artifacts = publish_sample(bundle)                       # ЕДИНСТВЕННЫЙ писатель (D6)
         если [] и is_published → артефакты status="reused" (rows из count_rows)
      8. read-back: panel = reader.read_panel(sample_id), market = reader.read_market(sample_id)
      9. return SampleBundle(..., sample_id=sample_id, artifacts=artifacts)
  on_sample(bundle) → ТОЛЬКО форвард bundle.artifacts (wiring), никакой публикации
  аналитика на фреймах ИЗ ClickHouse (runner дальше не меняется)
```

### 3.2 Переход (одноразово, без backfill)

Порядок включения, один раз:

1. Поднять `clickhouse` (`docker compose up -d clickhouse` или локальный сервер), прописать `TINVEST_CLICKHOUSE_HOST`.
2. Запустить любой live-прогон. `ensure_schema` создаёт `0002_market_source`, ingest качает 730 дней по каждому тикеру портфеля, каталог и снапшот публикуются.
3. Убедиться, что панель читается из CH (`read_panel`, `count_rows`) и `data/processed` не пополняется.
4. Старые файлы `data/processed/*` можно удалить вручную — они больше не источник истины и не читаются. Автоматическая миграция/удаление — вне скоупа.

Следствия, которые нужно принять как есть:

* **Пустая CH = 2 года истории.** 730 календарных дней ≈ 500 торговых баров — с запасом к дефолтному `min_bars=252`, поэтому холодный старт не отбрасывает тикеры по «слишком свежей» истории. Если `select_included` всё равно вернул пусто, а каталог непуст, сервис обязан залогировать `warning` (проверьте `min_bars` и полноту истории) — молчаливый пустой прогон недопустим.
* **Первый прогон долгий:** ~250 тикеров × 2 запроса (библиотека нарезает диапазон по годам, `get_intervals`, `t_tech/invest/services.py:300`) + пауза `BETWEEN_INSTRUMENTS_S` = несколько минут. Последующие прогоны — только докачка хвоста.
* **Возврата к файловой истине нет.** Legacy-код остаётся, но данные, собранные в CH, в файлы не выгружаются. Это осознанно.

---

## 4. Новые модули и контракты

### 4.1 `tinvest/clickhouse/candles.py` — SQL-слой свечей

Стиль `reader.py`/`publish.py`: явный `client`, параметризованные запросы (`{t:String}`, `{tickers:Array(String)}`, `{start:DateTime64(3)}`), ошибки оборачиваются в `ClickHouseStoreError`, `ClickHouseError` пробрасывается как есть.

```python
DEFAULT_CLASS_CODE: Final = "TQBR"

@dataclass(frozen=True)
class CandleState:
    n_rows: int
    min_time: datetime | None   # UTC
    max_time: datetime | None

def write_candles_daily(client, ticker: str, frame: CandleFrame, *,
                        class_code: str = DEFAULT_CLASS_CODE,
                        figi: str = "",
                        source: str = "api",
                        fetched_at: datetime | None = None) -> int
    # Нормализация: time→UTC, volume→int64, OHLC float64; не-finite → ClickHouseStoreError.
    # Пустой frame → 0, без соединения. insert_df("candles_daily", ...). Возвращает n строк.

def read_candles_daily(client, ticker: str, *,
                       class_code: str = DEFAULT_CLASS_CODE,
                       start=None, end=None) -> CandleFrame
    # SELECT ... FROM candles_daily FINAL
    # WHERE ticker={t} AND class_code={cc} [AND time ...] ORDER BY time.
    # Без start/end читается ВСЯ накопленная история (D2).
    # Типы как storage.io.read_candles (time UTC, volume int64, OHLC float64) → CandleFrame.build.
    # Нет строк → CandleFrame.blank() (НЕ ошибка: отличие от файлового read_candles осознанное).

def read_candles_bulk(client, tickers: Sequence[str], *,
                      class_code: str = DEFAULT_CLASS_CODE) -> dict[str, CandleFrame]
    # Один запрос ticker IN {tickers:Array(String)} AND class_code={cc} FINAL
    # ORDER BY ticker, time; groupby. Пустой список → {} без запроса (паттерн reader.read_panel).

def candle_state(client, ticker: str, *,
                 class_code: str = DEFAULT_CLASS_CODE) -> CandleState
    # SELECT count(), min(time), max(time) FROM candles_daily FINAL WHERE ticker={t} AND class_code={cc}

def count_candles(client, *, ticker: str | None = None,
                  class_code: str = DEFAULT_CLASS_CODE) -> int
```

### 4.2 `tinvest/clickhouse/catalog.py` — каталог и API тикеров

```python
def publish_catalog(client, catalog: UniverseFrame, *, tickers: Sequence[str],
                    min_bars: int, fetch_errors: list[dict]) -> list[dict]   # artifacts
    # catalog_id = catalog_content_id(catalog) (identity.py, аддитивно).
    # Порядок коммита: universe_catalog → fetch_errors → universe_builds (registry — маркер,
    # аналог sample_publications). Идемпотентно: ReplacingMergeTree upsert.
    # Пустой каталог: строки снапшота НЕ вставляем (insert_df пустого фрейма не вызываем),
    # registry-строка пишется (n_tickers=0) — аудит.

def read_catalog(client, *, catalog_id: str | None = None) -> UniverseFrame
    # None → latest_catalog_id; нет каталогов → UniverseFrame.blank().
    # Явный отсутствующий id → CatalogNotFound (новый класс в errors.py, аддитивно).
    # Нормализация типов ТОЧНО как read_universe (universe.py:367-390):
    # ipo_date UTC, lot/issue_size int64, nominal float64, 4 флага bool, 9 строковых колонок str.
    # ORDER BY ticker.

def latest_catalog_id(client) -> str | None
    # SELECT catalog_id FROM universe_builds FINAL ORDER BY built_at DESC, catalog_id DESC LIMIT 1

def included_tickers(*, client=None) -> list[dict[str, str]]
    # Replacement файлового included_tickers: latest каталог → included, sort ticker,
    # dicts {ticker, name, sector}.
    # CH disabled → ClickHouseDisabled; сервер недоступен → ClickHouseUnavailable.
    # Оба пробрасываются НАРУЖУ: слой API сам решает 503. Пустой каталог (нет билдов) → [].

def read_fetch_errors(client, *, catalog_id: str | None = None) -> pd.DataFrame
```

### 4.3 `tinvest/clickhouse/journals.py`

```python
def write_dropped_returns(client, sample_id: str, dropped: pd.DataFrame) -> int
    # Колонки как dropped_returns.csv: ticker, time, close_prev, close, simple_return, reason.
    # Пустой → 0. Идемпотентно по (sample_id, ticker, time).
def read_dropped_returns(client, sample_id: str) -> pd.DataFrame
```

### 4.4 Аддитивные расширения существующих модулей

* **`tinvest/execution/model.py` (новый, листовой):** `SampleKey`, `SampleBundle`, `sample_meta`. Зависимости — `pandas`, `stdlib`. Ломает цикл `execution/sample → market/service → clickhouse/publish → execution/sample` (D9). `execution/sample.py` и `execution/runner.py` ре-экспортируют эти имена, чтобы `conftest.py:106-111`, `import_parquet.py:105`, `api/sample.py`, `clickhouse/identity.py` (TYPE_CHECKING) продолжали работать без правок импортов.
* **`identity.py`** (+): `CATALOG_CONTENT_SCHEMA = 1`, `CATALOG_COLUMNS` (все 17 полей `UniverseFrame`), `catalog_content_id(catalog) -> "sha256:<32hex>"`. Домен `b"tinvest-catalog-v1\0"`, каноникализация как `_canonical_frame` (сортировка по ticker, `ipo_date` → UTC-naive, object→str). Существующий `sample_content_id` не трогаем.
* **`errors.py`** (+): `class CatalogNotFound(ClickHouseError)`.
* **`schema.py`** (+): пять DDL §2.1, `CH_MIGRATIONS += ("0002_market_source", (...))`.
* **`wiring.py`** (Δ): `on_sample` только перебирает `bundle.artifacts` (или `[]` для старых/демо-бандлов) и отдаёт их в `record`. Импорты `publish_sample`, `clickhouse_settings`, `ClickHouseError`, `logging` и ветка про `required` удаляются вместе с их тестами (§10.2). `with_analytics_store` сохраняет публичную сигнатуру (включая `on_artifact`) и `__name__`.
* **`execution/sample.py`**:
  * `SampleKey` (+ `as_of: date`, − `lookback_days`): `(as_of, min_bars, return_jump, refresh, tickers)`. Суточный ролловер = cache miss (D10).
  * `SampleBundle` (+поля с дефолтами): `sample_id: str | None = None`, `artifacts: list[dict[str, Any]] | None = None`. Дефолты нужны тестам/демо, а не обратной совместимости.
  * `SampleCache.__init__(self, max_entries=SAMPLE_CACHE_SIZE, *, service: MarketService | None = None)` — DI для тестов; дефолт `market_service`.
  * `get_or_build`: **двойная проверка кэша** — lookup под lock; промах → `self._service.build_sample(token, key)` **вне lock**; затем запись/eviction под lock. Два конкурентных одинаковых билда допустимы: `ReplacingMergeTree` + `sample_id` схлопывают результат, кэш останется один.
  * `cached_key = dataclasses.replace(key, refresh=False)` (с сохранением `as_of`); LRU, eviction без изменений.
  * Импорты `build_universe/load_panel/equal_weight_market/project_root/ResearchConfig` из этого модуля уходят (переключение рабочего пути, не удаление legacy).
* **`analytics/distribution.py`** (Δ): `DistributionConfig(figures_dir, universe: UniverseFrame)` — `universe` обязателен (проверять «отсутствие» не нужно, конструктор не даст); `universe_path` и `_read_universe_file` удаляются; `prepare` использует `self.config.universe`, проверка `panel.empty → ValueError("выборка пуста")` остаётся. Это последнее чтение `data/processed` в аналитике.

### 4.5 `tinvest/market/` — оркестрация (новый пакет, без файловых зависимостей)

```python
# tinvest/market/ingest.py
MARKET_HISTORY_DAYS: Final = 730   # 2 года: минимальное окно скачивания истории (D2)

@dataclass(frozen=True)
class IngestResult:
    ticker: str; mode: str            # initial | topup | refresh
    n_fetched: int; n_total: int
    window_start: datetime | None; window_end: datetime | None
    error: str | None                 # заполнен → см. политику §5

def ingest_ticker(client, token, *, ticker: str, figi: str,
                  class_code: str, refresh: bool) -> IngestResult
    # Политика §5, ретраи RETRY_PAUSES_S (импорт констант из research.universe).
    # Не бросает (кроме RunCancelled): ошибки → result.error.
    # check_cancel() между попытками.

# tinvest/market/service.py
class MarketService:
    def __init__(self, *, client_factory=get_client): ...   # DI для тестов
    def build_sample(self, token: str, key: SampleKey) -> SampleBundle   # §3.1
    # приватные: _collect_universe(today), _collect_panel(today) — псевдокод §5.2

market_service = MarketService()
```

Сервис **не знает `project_root`/`root`** — CH глобален, это устраняет корень P1-5. Доменные функции импортируются из `research.universe` / `research.panel` (модули смешанные legacy+domain; guard-тест §8 сверяет модуль-источник, поэтому `moscow_today`, `clean_ohlcv` и т.п. разрешены).

### 4.6 `client/candles.py` — аддитивное расширение

```python
def fetch_candles(token, config=None, *, allow_empty: bool = False,
                  since: datetime | None = None) -> CandleFrame
```

* `since` переопределяет `start = end - lookback`; сервис передаёт `since=now - MARKET_HISTORY_DAYS` для `initial`/`refresh` и `since=max_time` для `topup`. `FetchConfig.lookback_days` остаётся как поле конфига (валидируется), но вычисление окна сервисом от него не зависит.
* `allow_empty=True` → пустой ответ возвращает `CandleFrame.blank()` вместо `RuntimeError`.
* Дефолты сохраняют текущее поведение байт-в-байт → legacy-тесты не трогаются.

---

## 5. Политика инкрементального сбора

### 5.1 Таблица случаев (`ingest_ticker`)

| Состояние `candles_daily` | `refresh` | Режим | Окно API | `allow_empty` | Ошибка API после ретраев |
|---|---|---|---|---|---|
| нет строк | любой | `initial` | `[now − MARKET_HISTORY_DAYS, now]` | `False` | `result.error`, `n_total=0` → сервис: `exclude_reason=fetch_error`, журнал `stage=initial` |
| есть строки | `False` | `topup` | `[max_time, now]` | `True` | **D3 degraded**: `result.error`, `n_total>0` → тикер включается по накопленному, журнал `stage=topup`, warning в лог |
| есть строки | `True` | `refresh` | `[now − MARKET_HISTORY_DAYS, now]` | `False` | degraded (данные есть), журнал `stage=refresh` |

Нюансы:

* `MARKET_HISTORY_DAYS = 730` — **минимум** скачивания истории: если по тикеру нет данных, качаем за последние 2 года; если накопленной истории больше — читаем/используем её всю (панель не обрезается). Отдельного пользовательского параметра нет (D2).
* **2 года — это нижняя граница, а не потолок.** 730 дней ≈ 500 торговых баров, с запасом к `min_bars=252`. Если `select_included` вернул пусто, а каталог непустой, сервис **обязан** залогировать `warning` («каталог непустой, но не включён ни один тикер: проверьте `min_bars` и полноту истории»). Молчаливый пустой прогон недопустим.
* **Докачка перекрывает последний бар** (`from = max_time`, не `+1 день`): последняя свеча прошлого сбора могла быть незакрытой; upsert по `fetched_at` перезапишет её финальной версией. Сегодняшний незакрытый бар хранится сырым и отбрасывается `clean_ohlcv(today)` при сборке — ровно как в файловом мире.
* Пустой top-up (нет новых баров) — норма, `n_fetched=0`.
* `BETWEEN_INSTRUMENTS_S` пауза после **каждого реального API-вызова** (включая пустой top-up) — rate limit как legacy.
* Refresh **не сужает** историю: upsert только добавляет/обновляет. Это **Δ** относительно файлового мира, где `refresh=true` перезаписывал parquet более коротким окном (`universe.py:223`) и терял историю.
* `evaluations` (`n_bars`, `median_turnover`) считаются на свечах, **прочитанных из CH после ingest батчем** (`read_candles_bulk` → `clean_ohlcv`) — каталог гарантированно описывает данные в CH, а не in-memory смесь.
* `today` вычисляется **один раз** в `build_sample` и передаётся в `_collect_universe`/`_collect_panel`: сборка, пересёкшая полночь МСК, не должна оценивать каталог по одному cutoff, а панель по другому.

### 5.2 Псевдокод оркестрации

```python
def _collect_universe(client, token, config, today):
    shares = Client(token).instruments.shares(INSTRUMENT_STATUS_BASE)   # тот же вызов
    cards = sorted((card_row(s) for s in shares if passes_card_filter(s)), key=ticker)
    cards = [c for c in cards if c["ticker"] in set(config.tickers)]
    missing → logger.warning (тот же текст)
    errors = []; evaluations = {}; reasons = {}
    for card in cards:
        check_cancel()
        res = ingest_ticker(client, token, ticker=..., figi=..., class_code=..., refresh=...)
        if res.error:
            errors.append({ticker, figi, stage: res.mode, error: res.error})
            if res.n_total == 0:
                reasons[ticker] = EXCLUDE_FETCH_ERROR
        time.sleep(BETWEEN_INSTRUMENTS_S)
    # ОДИН запрос на весь портфель вместо N
    frames = read_candles_bulk(client, [c["ticker"] for c in cards])
    for card in cards:
        cleaned = clean_ohlcv(pd.DataFrame(frames.get(ticker, CandleFrame.blank())), today=today)
        evaluations.append(CandidateEval(ticker, figi, len(cleaned), median_turnover_rub(cleaned, lot)))
    reasons.update(select_included(evaluations, min_bars=config.min_bars))
    if not any(reason == "" for reason in reasons.values()) and cards:
        logger.warning("Каталог непустой, но не включён ни один тикер: проверьте min_bars и полноту истории")
    rows → нормализация типов КАК в build_universe (universe.py:329-354) → UniverseFrame.build
    artifacts = publish_catalog(client, catalog, tickers=config.tickers,
                                min_bars=..., fetch_errors=errors)
    return read_catalog(client, catalog_id=catalog_content_id(catalog)), artifacts

def _collect_panel(client, universe, *, return_jump, today):
    included = universe.loc[universe["included"]]
    frames = read_candles_bulk(client, [str(t) for t in included["ticker"]])   # ОДИН запрос
    panels = []; dropped = []
    for row in included.itertuples():
        check_cancel()
        cleaned = clean_ohlcv(pd.DataFrame(frames.get(str(row.ticker), CandleFrame.blank())),
                              today=today)
        part, drop = _ticker_panel_rows(cleaned, ticker=..., lot=..., sector=...,
                                        share_type=..., return_jump=return_jump)
        ...
    # concat + нормализация КАК load_panel (panel.py:183-192) → PanelFrame
    return panel, dropped_concat   # НИКАКИХ CSV
```

---

## 6. Идемпотентность, конкурентность, отмена, crash-consistency

* **Повторный прогон без изменений данных:** ingest докачает 0–1 бар → каталог тот же `catalog_id` (upsert) → панель тот же `sample_id` → `publish_sample` skip → артефакты `status="reused"` (`count_rows`). Ничего не дублируется.
* **Повторный прогон на следующий день:** `SampleKey.as_of` изменился → cache miss → докачка хвоста. В пределах одного дня — из памяти (осознанно).
* **Crash между записями:** порядок коммита — свечи → каталог-снапшот → `fetch_errors` → `universe_builds` (маркер); dropped → `panel_daily` → `market_daily` → `sample_publications` (маркер). Смерть до маркера → следующий прогон перезаписывает (Replacing схлопнет), маркер появляется ровно раз. Orphan `dropped_returns` без sample-registry возможен при смерти между ними — приемлемо (читается только по `sample_id`, объёмы малы), GC не вводим.
* **Конкурентные портфели (TUI+API):** сборка идёт **вне lock**, поэтому второй прогон не ждёт первый полностью. Свечи глобальные по тикеру — upsert безопасен, гонка fetch даёт дубли, которые схлопываются; каталоги и снапшоты разнесены по id. Два конкурентных билда одного ключа тоже допустимы: оба публикуют одинаковый контент, `sample_id` совпадает, второй `publish_sample` видит `is_published`. P1-5 закрыт. `migrate.ensure_schema` уже конкурентно-безопасен (docstring `migrate.py`).
* **Отмена:** `check_cancel()` в циклах ingest/панели и между фазами; `RunCancelled` не оборачивается в `ClickHouseStoreError` (паттерн `publish.py:107-110`).
* **Недоступный сервер:** `ClickHouseUnavailable` → `reset_client()` → проброс → прогон ERROR с текстом; кэш LRU не заполняется битым бандлом (исключение летит до записи в кэш).
* **`sample_id` устойчив к read-back:** reader нормализует `volume/lot → int64`, `log_return NULL → NaN`, порядок `ORDER BY ticker, time` совпадает с порядком `load_panel` (каталог отсортирован по ticker). Parity-тест обязан проверить `sample_content_id(bundle) == sample_id` после read-back (хэш чувствителен к dtype).

---

## 7. Точки изменения существующего кода

| Файл | Изменение | Характер |
|---|---|---|
| `tinvest/execution/model.py` | **новый листовой модуль**: `SampleKey`, `SampleBundle`, `sample_meta` | разрыв цикла (D9) |
| `tinvest/clickhouse/schema.py` | +5 DDL, `class_code`/`figi` в свечах, +версия `0002_market_source` | аддитивно |
| `tinvest/clickhouse/identity.py` | +`catalog_content_id`, `CATALOG_COLUMNS`, `CATALOG_CONTENT_SCHEMA` | аддитивно |
| `tinvest/clickhouse/errors.py` | +`CatalogNotFound` | аддитивно |
| `tinvest/clickhouse/wiring.py` | **Δ**: только форвард `bundle.artifacts`; `publish_sample`, `clickhouse_settings`, `ClickHouseError` и политика `required` удаляются | сужение |
| `tinvest/clickhouse/config.py` | только docstring: `TINVEST_CLICKHOUSE_REQUIRED` — legacy, ignored | docstring |
| `tinvest/client/candles.py` | `fetch_candles(..., allow_empty=False, since=None)` | аддитивно |
| `tinvest/execution/sample.py` | ре-экспорт из `model.py`; `SampleKey` +`as_of` −`lookback_days`; `SampleCache` DI, сборка вне lock; убрать `project_root`/`ResearchConfig`/файловые импорты | переключение рабочего пути |
| `tinvest/execution/runner.py` | `SampleKey(as_of=moscow_today(), ...)`, без `lookback_days`; `_run_distribution` передаёт `universe=bundle.universe`, удаляет tmp-parquet каталога (tmp-figures остаётся). Остальное — без изменений | переключение |
| `tinvest/catalog.py` | удалить `FieldSpec("lookback_days", ...)` из `SAMPLE_FIELDS` (строка 36) | **Δ формы** (D2) |
| `tinvest/analytics/distribution.py` | `DistributionConfig(figures_dir, universe: UniverseFrame)`; удалить `universe_path`/`_read_universe_file` | **Δ** (D7) |
| `tinvest/api/app.py` | `/api/tickers` → `clickhouse.catalog.included_tickers`; `ClickHouseDisabled`/`ClickHouseUnavailable` → `HTTPException(503)` с текстом (никогда не `[]`) | переключение |
| `tinvest/tui/app.py` | doctor: вместо `universe_path` (`1810-1812`) — проверка каталога в CH; пикер тикеров (`1832-1841`) → `clickhouse.catalog.included_tickers`; ошибка CH → «каталог недоступен», не пустой список | переключение |
| `tinvest/research/__main__.py` | сбор через `market_service` (`SampleKey` из `load_research_settings`), `DistributionConfig(universe=catalog)`; CSV/PNG результатов аналитики остаются файлами (это не рыночные данные); без CH → понятная ошибка до сбора | переключение |
| `tinvest/tui/cli.py` | без изменений (live уже через wiring); demo не трогаем | — |
| `tinvest/clickhouse/import_parquet.py` | legacy, не используется; одна правка `SampleKey(as_of=moscow_today(), ...)`, иначе модуль не запустится после смены сигнатуры | legacy-фикс |
| `docker-compose.yml` | удалить сервис `frontend` (`86-92`); `backend.depends_on` += `clickhouse: condition: service_healthy`; комментарий volume `./src/backend/data` (run-history/demo) | ops (D13) |
| `README.md` | удалить frontend-разделы (`16, 33, 43, 73-77, 112-140`); добавить «Market data: ClickHouse source of truth», диаграмму §2, cold-start runbook, legacy-инвентарь | docs |
| `.env.example`, `src/backend/.env.example` | CH обязателен для live; пустой host отключает live-сбор, demo работает; убрать `TINVEST_CLICKHOUSE_REQUIRED`; `TINVEST_RESEARCH_LOOKBACK_DAYS` — legacy | ops |

**Прочие `SampleKey`/`DistributionConfig`-сайты:** `tests/conftest.py:109`, `tests/test_analytics_small_sample.py:68`, `tests/test_clickhouse_identity.py:96`, `tests/test_execution_portfolio.py:100,240`, `tests/test_task1_panel.py:110,204`, `tests/test_chart_series.py:89`, `tinvest/clickhouse/import_parquet.py:109`, `tinvest/execution/runner.py:70`, `tinvest/execution/sample.py:83`. `ResearchConfig` не удаляем: он остаётся для legacy `build_universe`, но сервис его не использует (`lookback_days` в нём — legacy-поле).

**Проверить при реализации (omitted-файлы бандла):** `tui/commands/registry.py`, `tests/test_tui_commands.py`, `tests/test_api_app.py`, `runs/service.py`, `common/paths.py`, `portfolios/models.py` — на вызовы файлового рынка и на захардкоженный список полей формы (grep §15). Особое внимание: `test_tui_commands.py:329` фиксирует словарь дефолтов с `lookback_days`.

---

## 8. Legacy-инвентарь и guard «не используется»

**Не редактируем** (C1/R4): `storage/io.py`, `storage/__init__.py`, файловые функции `research/universe.py` (`build_universe`, `_load_or_fetch_candles`, `read_universe`, `included_tickers`, `universe_path`, `fetch_errors_path`, `processed_dir`) и `research/panel.py` (`load_panel`, `dropped_returns_path`), `clickhouse/publish.py`, `reader.py`, `migrate.py`, `client.py`, `import_parquet.py` (кроме одной строки `as_of`), `tui/demo.py`, весь `runs/*` (BR3). Допустимо добавлять docstring-пометку «legacy, not used by live path».

**Новый архитектурный guard-тест** `tests/test_no_legacy_file_market_path.py`: AST-скан модулей рабочего пути (`tinvest/execution/*`, `tinvest/api/*`, `tinvest/market/*`, `tinvest/analytics/distribution.py`, `tinvest/clickhouse/wiring.py`, `tinvest/clickhouse/schema.py`, `tinvest/clickhouse/candles.py`, `tinvest/clickhouse/catalog.py`, `tinvest/clickhouse/journals.py`, `tinvest/research/__main__.py`, `tinvest/tui/cli.py`, `tinvest/tui/app.py`) на **запрещённые пары (модуль-источник, имя)**:

| Запрещённый источник | Имена |
|---|---|
| `tinvest.storage` / `tinvest.storage.io` | `write_candles`, `read_candles`, `candles_dir` |
| `tinvest.research.panel` | `load_panel`, `dropped_returns_path` |
| `tinvest.research.universe` | `build_universe`, `read_universe`, `universe_path`, `included_tickers`, `fetch_errors_path`, `processed_dir` |

Сравнение — **точное по (модуль, имя)**, не по подстроке: `read_candles_daily`/`write_candles_daily` из `tinvest.clickhouse.candles` и `included_tickers` из `tinvest.clickhouse.catalog` легальны. Разрешены доменные имена из `research.universe`: `clean_ohlcv`, `_ticker_panel_rows` (из `research.panel`), `equal_weight_market`, `select_included`, `card_row`, `passes_card_filter`, `median_turnover_rub`, `moscow_today`, `RETRY_PAUSES_S`, `BETWEEN_INSTRUMENTS_S`, `EXCLUDE_*`. CLI `import_parquet` и тесты — вне скана. Это машинная гарантия A4 вместо честного слова.

---

## 9. Переход без backfill

Отдельной CLI-команды импорта нет: она была бы вторым путём в единственное хранилище и обсуживала бы данные, которые не являются истиной. Переход — это просто первый live-прогон (§3.2).

* `data/processed/*` после переключения не читаются; удаление старых файлов — ручное, вне скоупа.
* `import_parquet.py` остаётся в репозитории как legacy (не используется): единственная правка — `SampleKey(as_of=...)`, чтобы модуль не был заведомо нерабочим.
* В переходе нет `--verify`, нет `mtime`-приоритетов и нет команды импорта: единственный штатный производитель строк в `candles_daily` — API (`source='api'`).
* Если заказчик захочет «залить историю» — это отдельная разовая задача по §9.1, а не скрытая фича текущего перехода.

### 9.1 Если позже понадобится разовый перенос файлов (не часть перехода)

Да, это возможно, и схема для этого уже готова (D14): `source` + переопределяемый `fetched_at`, ключ `(ticker, class_code, time)`. Правила, чтобы не испортить единственный источник истины:

1. **Переносим только свечи:** `data/processed/*/candles.parquet` → `candles_daily`. Каталог, панель, рынок, `dropped_returns`, `fetch_errors` переносить не нужно: первый live-прогон пересобирает каталог одним вызовом `instruments.shares`, а панель и рынок — из свечей в CH.
2. `fetched_at = mtime файла` (или `now() - 1s`), но **никогда не `now()`**: строки, полученные из API позже, должны выигрывать у импортированных. Это единственное место, где порядок версий имеет значение.
3. `class_code`/`figi` — из `universe.parquet` по тикеру; нет записи → `'TQBR'`/`''` + warning в сводке.
4. `drop_duplicates("time", keep="last")` на тикер до вставки: в файлах могли остаться дубли, а `ReplacingMergeTree` схлопывает только по версии.
5. `source='backfill'` — провенанс, чтобы в SQL было видно происхождение строки.
6. После импорта обычный live-прогон: каталог из API, панель из CH, `topup` — только хвост (пара дней), т.е. ожидание API сводится к секундам.
7. Импорт не делает файлы истиной: более старый `fetched_at` не перезаписывает то, что уже есть в CH.

---

## 10. Тест-план

### 10.1 Замораживаем (обязаны проходить без правок)

`test_universe_portfolio`, `test_clickhouse_publish`, `test_clickhouse_reader`, `test_clickhouse_schema`, `test_clickhouse_config` (0001 и `publish_sample` нетронуты; schema-тест append-only пройдёт с 0002), `test_task2..5`, `test_analytics_small_sample`, `test_runs_*`, `test_db_config`, `test_store_contract`, `test_portfolios`, `test_tui_app`, `test_tui_cli`, `test_tui_render`, `test_reliability`.

### 10.2 Обновляем (тесты рабочего пути — легитимно)

| Тест | Что меняется |
|---|---|
| `test_execution_portfolio.py` | `_install_builders` → fake `MarketService` через DI `SampleCache(service=...)` (счётчики builds, проверка что каталог и панель из одного билда); `_key(index)` — вместо `lookback_days` варьирует `min_bars`/`as_of`; новые кейсы: смена `as_of` = cache miss, тот же `as_of` = hit; два потока не блокируют друг друга (сборка вне lock); `test_distribution_reads_the_sample_catalog_not_the_file` → проверяет `config.universe` (тикеры AAA/BBB) |
| `test_task1_panel.py`, `test_chart_series.py` | `DistributionConfig(..., universe=<фрейм>)` вместо `universe_path`; кейс «пустая панель» — `universe=UniverseFrame.blank()` |
| `tests/conftest.py`, `test_analytics_small_sample.py`, `test_clickhouse_identity.py` | `SampleKey(..., as_of=date(2024,1,1))` вместо `lookback_days` |
| `test_tui_commands.py` | дефолты формы без `lookback_days` (`72, 148, 329, 336`); `sample.lookback_days` → `sample.min_bars` |
| `test_clickhouse_wiring.py` | **переписать**: `artifacts=None` → ничего; `artifacts=[a]` → форвард в `on_artifact` и в результат; `publish_sample` не вызывается (нет такого атрибута); кейсы про `required`/`status="error"` удалить вместе с кодом |
| `test_clickhouse_integration.py` | `_TABLES` += 5 новых таблиц (fixture drop/recreate); `ensure_schema` тест проверяет обе версии |
| `test_api_app.py` | новый кейс `/api/tickers`: CH disabled → 503; unreachable → 503; пустой каталог → `[]` |

### 10.3 Новые

**Юнит (герметичные, fake-client):**
* `test_clickhouse_candles.py`: нормализация/не-finite→ошибка, параметризация SQL, пустой frame, `candle_state`, bulk, `class_code` в ключе и в WHERE (один тикер на двух площадках не смешивается), `source` по умолчанию `'api'` и явный провенанс, `FINAL` в каждом SELECT.
* `test_clickhouse_catalog.py`: roundtrip типов (17 колонок, точно `read_universe`), latest-resolution, `CatalogNotFound`, пустой каталог → registry row без пустого `insert_df`, `included_tickers` disabled/unavailable → проброс, пустой каталог → `[]`.
* `test_clickhouse_journals.py`: dropped roundtrip, пустой журнал.
* `test_catalog_identity.py`: стабильность к порядку строк, чувствительность к `included`/`lot`/`ipo_date`, naive/aware timestamps.
* `test_market_ingest.py`: таблица §5.1 целиком (initial/topup/refresh × успех/пусто/ошибка), окно `MARKET_HISTORY_DAYS` для initial/refresh, перекрытие последнего бара, ретраи, degraded, паузы, `check_cancel`.
* `test_market_service.py`: оркестрация с fake store + fake API; disabled → ошибка с текстом; `today` вычисляется один раз; чтения — батчем (ровно один `read_candles_bulk` на фазу); warning при `n_included == 0`; порядок записей (dropped до registry); read-back подменяет фреймы; артефакты reused; пустой портфель → blank + runner-ошибка «нет данных» сохраняется.
* `test_no_legacy_file_market_path.py` (§8), включая негатив: `read_candles_daily` не считается нарушением, `from tinvest.storage import read_candles` — считается.
* **Parity-тест (A5)** `test_market_parity.py`: синтетические свечи одних и тех же тикеров → путь A: `write_candles` + файловый `load_panel` (legacy в тесте легитимен); путь B: in-memory fake CH-store (эмуляция upsert `drop_duplicates(ticker,time,keep=last)`) + `_collect_panel`. Assert: панели идентичны (значения, dtypes, позиции NaN, порядок после сортировки), `equal_weight_market` идентичен, `sample_content_id` совпадает до/после read-back. Основа — одинаковая доменная функция; вес гарантии лежит на интеграционном аналоге.
* **Guard A1**: полный `build_sample` с fake store в `tmp_path` → `not (tmp_path/"data"/"processed").exists()`.

**Интеграционные (opt-in `-m clickhouse`, реальный сервер):**
* candles ingest → SQL-чтение по тикеру (A2), инкрементальная докачка, refresh-upsert без дублей (`FINAL`), read-back `sample_id` совпадает (обязательный parity).
* catalog roundtrip + latest + параллельные портфели не перетираются.
* полный pipeline: collect → publish → read-back → `count_rows` совпадает.
* холодный старт: пустая CH → один `build_sample` → каталог, панель и рынок читаются, `data/processed` не появился.

---

## 11. Фазы реализации (порядок для агента)

Каждая фаза — отдельный коммит, сюита зелёная по завершении.

| Фаза | Содержание | Acceptance фазы |
|---|---|---|
| **0. Инвентаризация + уборка** | Прочитать omitted-файлы (§7, §15), зафиксировать все точки вызова файлового рынка; удалить сервис `frontend` и frontend-разделы README/.env (D13) | список точек переключения полон; `docker compose config` валиден без `src/frontend` |
| **1. Схема** | `0002_market_source` DDL (+`class_code`/`figi`), `CatalogNotFound` + schema-contract тесты | `test_clickhouse_schema` расширен, миграции идемпотентны на реальном сервере |
| **2. SQL-слой** | `candles.py`, `catalog.py`, `journals.py`, `catalog_content_id` + юнит-тесты | roundtrip типов, параметризация, `class_code` в ключе, `FINAL` везде |
| **3. Ingest** | `MARKET_HISTORY_DAYS`, `fetch_candles(allow_empty, since)`, `market/ingest.py` + юнит-тесты политики | таблица §5.1 покрыта полностью |
| **4a. Модель + DI** | `execution/model.py`, ре-экспорты, `SampleKey.as_of`, `SampleBundle` +поля, `SampleCache` DI + сборка вне lock (старый путь сборки ещё жив) | `test_execution_portfolio` зелёный на fake-сервисе; `python -c "import tinvest.execution"` и `import tinvest.market.service` без ошибок |
| **4b. Переключение** | `get_or_build` → `market_service.build_sample`; wiring → только форвард артефактов; D6 | `build_sample` end-to-end на fake store; guard A1; wiring-тесты (новые) зелёные |
| **5. Потребители** | `DistributionConfig.universe`, `_run_distribution` без tmp-parquet, `/api/tickers` → CH (503), `tui/app.py` (doctor+пикер), `catalog.py` без `lookback_days`, `research/__main__` → сервис | обновлённые тесты рабочего пути зелёные; legacy-тесты нетронуты и зелёные |
| **6. Ops/Docs** | compose `depends_on: clickhouse healthy`, `.env.example`, README (cold start) | `docker compose up` → live-прогон проходит, `data/processed` не создаётся |
| **7. Верификация** | parity-тест, integration-сюита на реальном CH, guard-тест, полный холодный прогон | все A1–A5 (§14) подтверждены тестами |

---

## 12. Риски и смягчения

| Риск | Смягчение |
|---|---|
| Циклический импорт при переключении `SampleCache` на сервис | Листовой `execution/model.py` (D9) + фаза 4a отдельно от 4b; smoke импортов в acceptance |
| Дрейф типов при read-back меняет `sample_id`/метрики | Parity-тест + assert идентичности `sample_id` до/после read-back; нормализация reader контрактована §4.1–4.2 |
| Случайный вызов legacy из рабочего пути | AST guard-тест (§8, по модулю-источнику) + grep-инвентаризация фазы 0 |
| **Холодный старт: ~500 API-запросов (2 года на тикер)** | Одноразово и ожидаемо; кэш `as_of` исключает повтор в тот же день; при желании сократить ожидание — разовый перенос файлов (§9.1) |
| **Первый прогон долгий (250 API-вызовов)** | Ожидаемо и одноразово; кэш `as_of` исключает повтор в тот же день; прогресс виден в логе фаз |
| `FINAL` дорог на больших объёмах | Текущие объёмы (~250 тикеров ≈ 200k строк) малы; при росте — `argMax`-паттерн, отдельная задача |
| Два конкурентных билда одного ключа (сборка вне lock) | Допустимо: контент идентичен, `sample_id` схлопывается в `ReplacingMergeTree`, второй писатель видит `is_published` |
| CH лёг посреди прогона | Прогон ERROR с текстом; частичные записи идемпотентно чинятся следующим прогоном (§6) |
| Семантика окна изменилась (D2) | Задокументировано в README; параметра больше нет, окно — константа; другой горизонт — новая константа, не UI-контрол |
| Старые чаты/настройки содержат `lookback_days` | Игнорируется при разборе `sample` (неизвестные ключи не влияют на `SampleKey`); миграция данных не нужна |
| `docker compose up` не собирается из-за `frontend` | Фаза 0 удаляет сервис (D13) |
| TUI-команды читают файловый каталог (omitted) | Фаза 0 обязательна; guard-тест включает `tui/app.py`, §7 содержит его |

---

## 13. Что осознанно НЕ делаем

* Не удаляем и не рефакторим legacy-функции; не вводим dual-backend флаг.
* **Не поддерживаем штатный backfill и импорт из файлов**, не мигрируем `data/processed` и не обеспечиваем обратную совместимость с файловым хранилищем (Q3). Разовый перенос свечей — отдельная одноразовая задача по §9.1, не часть перехода.
* Не трогаем RunStore/PostgreSQL (BR3), demo TUI, `publish_sample`/`reader`/0001.
* Не храним очищенные свечи отдельной таблицей; не вводим TTL; не строим SQL-вьюху панели на лету.
* Не оставляем пользовательский `lookback_days` (D2): окно — константа.
* Не расширяем каталог на «весь TQBR вне портфеля» — текущая семантика портфельная; future extension.
* Не вводим GC для `dropped_returns`/старых снапшотов `panel_daily`.
* Q6 (экстрактор DDL) — отдельная задача.

---

## 14. Трассировка требований

| Требование | Механизм | Подтверждение |
|---|---|---|
| A1: нет файлов рынка в `data/processed` | Сервис без `root`; единственные файловые писатели — legacy (не вызываются) | Guard A1-тест + AST guard + docker-смоук |
| A2: свечи любого тикера SQL-запросом | `candles_daily` + `read_candles_daily`/`read_candles_bulk` | Integration: insert → `SELECT ... WHERE ticker` |
| A3: панель/рынок через CH | Write → read-back в `build_sample`; `panel_daily/market_daily` из свечей CH; `distribution` больше не читает файл каталога | `test_market_service` + integration pipeline |
| A4: файловый код жив, покрыт тестами, не в рабочем пути | Legacy нетронут; замораживаемые тесты; AST guard по модулю-источнику | §10.1 зелёные без правок + guard |
| A5: результаты аналитики не меняются | Доменные функции без изменений; parity на идентичных свечах | `test_market_parity` + все `test_task*` зелёные |
| R1: свечи + панель + рынок | `candles_daily` (сырые) + `panel_daily`/`market_daily` (снапшоты) | Integration + read-back |
| R2: рабочий путь не пишет рыночные файлы | Ни один модуль рабочего пути не вызывает `storage`/`research.panel.load_panel`; `distribution` получает каталог в памяти | AST guard (§8) + A1 |
| R3: весь сбор в CH | Ingest/catalog/journals пишут в CH; API остаётся источником скачивания (C2) | Инвентаризация фазы 0 + guard |

---

## 15. Команды инвентаризации для фазы 0

```bash
cd src/backend
grep -rn --include='*.py' -E 'write_candles|read_candles|candles_dir|load_panel|build_universe|read_universe|universe_path|included_tickers|dropped_returns_path|fetch_errors_path|processed_dir' tinvest/ \
  | grep -vE 'tinvest/(storage|research/(universe|panel)|clickhouse/import_parquet)\.py'
```

Каждый hit вне legacy-модулей — точка переключения из таблицы §7 (или новая, добавить в план). Особое внимание: `tui/app.py:1810-1841`, `tui/commands/registry.py`, `api/app.py`, `execution/runner.py:176-185`, `analytics/distribution.py:159-162`.

Дополнительно — фронтенд-остатки и форма:

```bash
grep -rn -i 'frontend' docker-compose.yml README.md .env.example src/backend/.env.example
grep -rn 'lookback_days' src/backend/tinvest src/backend/tests
```

---

**Итог для реализатора:** начинай с фазы 0 и двигайся по таблице §11; контракты §4 и DDL §2 фиксированы, политику §5 не менять. Единственный писатель снапшота — сервис (D6), backfill отсутствует (Q3), открытых вопросов нет. Если реализация упрётся в семантическое место, которого здесь нет, — обсудить с заказчиком, а не решить молча.
