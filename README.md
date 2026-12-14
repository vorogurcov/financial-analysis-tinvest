# Tinvest

Финансовая аналитика российского рынка на основе T-Invest API.

## Структура

```
.
├── docker-compose.yml
├── src
│   └── backend/          # FastAPI + аналитика (Python 3.12, uv)
│       ├── Dockerfile
│       ├── .env.example
│       ├── tinvest/
│       └── tests/
├── plans/
└── ...
```

Backend — самостоятельный проект со своим `.env`, Dockerfile'ом и
зависимостями. Корневой `docker-compose.yml` связывает его с PostgreSQL и
ClickHouse.

## Быстрый старт (Docker)

Нужны Docker и Docker Compose v2.

```bash
cp src/backend/.env.example src/backend/.env     # затем вписать TINVEST_TOKEN
cp .env.example .env                             # пароли PostgreSQL и ClickHouse для compose
docker compose up --build
```

- API: <http://127.0.0.1:8000/api/health>
- Swagger: <http://127.0.0.1:8000/docs>

`docker compose` поднимает три сервиса: `db` (PostgreSQL 16),
`clickhouse` (рыночные данные и аналитические снимки) и `backend`. Backend
стартует только после `pg_isready` и `SELECT 1` в ClickHouse; по умолчанию он
пишет историю прогонов в БД (`TINVEST_RUN_STORE=postgres`). Порты БД и
ClickHouse наружу не публикуются — они нужны с хоста только для
`pg_import`/`psql`/DBeaver, и тогда их можно раскомментировать в
`docker-compose.yml`.

Остановить: `Ctrl+C` или `docker compose down` (данные БД остаются в volumes
`pgdata` и `clickhouse_data`; `docker compose down -v` удаляет и их).

ClickHouse — **единственный источник истины** для рыночных данных: свечи,
каталог бумаг, журналы сбора и публикуемые снимки панели. Подробности,
переменные, SQL и cold-start — в разделе
[«Рыночные данные: ClickHouse»](#рыночные-данные-clickhouse-как-источник-истины)
ниже и в
[`src/backend/README.md`](src/backend/README.md#рыночные-данные-clickhouse).
Каталог `src/backend/data` больше не пополняется рыночными файлами: в нём
остаются только история прогонов и состояние TUI.

Чтобы вернуться к файловой истории прогонов без БД, задайте
`TINVEST_RUN_STORE=file` в корневом `.env` (или уберите
`TINVEST_DATABASE_URL` из окружения backend).

### Запуск по отдельности

```bash
docker compose up --build backend    # только API, :8000
```

Сервис читает собственный env-файл `src/backend/.env`.

## Переменные окружения

### Backend — `src/backend/.env`

| Переменная | Назначение |
| --- | --- |
| `TINVEST_TOKEN` | токен T-Invest API (обязателен) |
| `TINVEST_RESEARCH_LOOKBACK_DAYS` | legacy: окно сбора теперь константа (`MARKET_HISTORY_DAYS = 730`); переменная больше не влияет на сбор |
| `TINVEST_RESEARCH_COMPARE_TICKER` | тикер для сравнения (опционально) |
| `TINVEST_API_HOST` / `TINVEST_API_PORT` | адрес локального uvicorn |
| `TINVEST_CORS_ORIGINS` | origin'ы через запятую для локальной разработки |
| `TINVEST_RUN_STORE` | хранилище истории: `auto` / `file` / `postgres` |
| `TINVEST_DATABASE_URL` | PostgreSQL DSN (fallback: `TINVEST_DB_DSN`) |
| `TINVEST_RUNS_DIR` | каталог файловой истории (по умолчанию `data/state/runs`) |
| `TINVEST_OWNER_HOST` | стабильный владелец прогонов (в Docker — `backend`) |
| `TINVEST_CLICKHOUSE_HOST` | хост ClickHouse; **обязателен для live-сбора**, пусто = live недоступен (demo и тесты работают) |
| `TINVEST_CLICKHOUSE_DB` / `TINVEST_CLICKHOUSE_USER` / `TINVEST_CLICKHOUSE_PASSWORD` | база и доступ к ClickHouse |
| `TINVEST_CLICKHOUSE_REQUIRED` | legacy, игнорируется: ошибка ClickHouse фатальна по определению |

В Docker значения `TINVEST_API_HOST=0.0.0.0` и `TINVEST_API_PORT=8000`
задаются в `docker-compose.yml` и переопределяют `.env`.

### Корневой `.env` — `db` для docker compose

| Переменная | Назначение |
| --- | --- |
| `TINVEST_POSTGRES_DB` / `TINVEST_POSTGRES_USER` | имя БД и пользователь |
| `TINVEST_POSTGRES_PASSWORD` | пароль (смените дефолт) |
| `TINVEST_RUN_STORE` | `postgres` (по умолчанию в compose) или `file` |
| `TINVEST_POSTGRES_PORT` | порт на хосте, если раскомментировать `ports` |
| `TINVEST_CLICKHOUSE_DB` / `TINVEST_CLICKHOUSE_USER` | база и пользователь ClickHouse |
| `TINVEST_CLICKHOUSE_PASSWORD` | пароль ClickHouse (смените дефолт) |
| `TINVEST_CLICKHOUSE_HTTP_PORT` | порт 8123 на хосте, если раскомментировать `ports` |

## Локальная разработка без Docker

### Backend

```bash
cd src/backend
cp .env.example .env
uv sync
uv run python -m tinvest.api     # http://127.0.0.1:8000
```

### TUI

Терминальный клиент работает без FastAPI и без браузера: он вызывает тот же
`run_experiment()` в процессе и сохраняет прогоны в `src/backend/data/state/runs`.

```bash
cd src/backend
uv sync --extra tui
uv run tinvest-tui --demo      # синтетические данные, без токена и сети
uv run tinvest-tui             # реальные эксперименты, TINVEST_TOKEN из .env
uv run tinvest-tui --store postgres --database-url postgresql://...
```

`--demo` всегда файловый. Без флага `--store` не-demo режим выбирает хранилище
по `TINVEST_RUN_STORE`/`TINVEST_DATABASE_URL`; без DSN остаются файлы.

Это исследовательский чат: лента результатов, composer и slash-команды.
Чаты (`/new`, `/chats`) хранят свою ленту и контекст, `/run` и `/demo`
запускают эксперимент, `/stop` (или `Ctrl+C`) отменяет прогон, `Ctrl+R` ищет
по чату. Прогоны исполняются по одному: второй встаёт в очередь и стартует
автоматически, а переключение чатов не блокируется — результат остаётся в
чате, из которого запущен. `←` на пустом composer открывает экран сессий с
активным прогоном и очередью. Режим графиков (`data` — скрыто в TUI по
умолчанию, `charts` — показывать в TUI, `save` — сохранять PNG в папку со
ссылкой в чате) и тема переключаются на строчном экране `/settings` (или через
`/theme`) с автосохранением; в `data` явный `/charts` показывает графики только
до смены режима или перезапуска. Настройки и чаты лежат рядом с прогонами в
`data/state`.

### Портфели

Каждый прогон идёт по одному портфелю — именованному набору тикеров. При первом
запуске создаётся `default` из 15 бумаг (`SBER, LKOH, GAZP, VTBR, T, YDEX, X5,
ROSN, NVTK, GMKN, PLZL, TATN, MOEX, CHMF, MTSS`); он защищён от удаления,
переименования и правки состава и при повреждении файла восстанавливается.

- Портфели лежат в `data/state/portfolios/<id>.json` (рядом с `chats/`); `--runs-dir`
  переносит их вместе с чатами.
- Активный портфель хранится в чате: `/portfolio` — показать, `/portfolio use
  <имя>` или просто `/portfolio <имя>` — переключить, `/portfolios` — пикер
  (создание, имя, состав, удаление двойным `d`).
- `/portfolio new <имя> <TICKERS…>` создаёт портфель и переключает на него;
  `/portfolio edit` — форма «имя + состав»; `/portfolio add|remove <TICKERS…>`
  правит состав. Пустой портфель запрещён, кап — 500 тикеров.
- Состав прогона фиксируется в `run.sample.portfolio`, поэтому правка или
  удаление портфеля не меняет историю, а `/clone` переносит портфель в чат.
- Режима «весь рынок» больше нет: `research __main__` считает по `default`
  (15 имён), а не по top-80 по обороту. `TINVEST_RESEARCH_MAX_NAMES` не читается.
- Эксперименты `correlation`, `hypotheses` и `vol_forecast` рассчитаны на
  кросс-секцию (20/15/40 имён). На меньшем портфеле они всё равно выполняются,
  но пишут жёлтое предупреждение в `/log` и в карточку прогона: результаты
  могут быть менее надёжными. Порог в форме — рекомендуемый минимум.

Полный список команд, клавиш и ограничений — в
[`src/backend/README.md`](src/backend/README.md#tui).

## Рыночные данные: ClickHouse как источник истины

Рыночные данные живут **только** в ClickHouse. Файловое хранилище
(`data/processed/*.parquet`, `universe.parquet`, `dropped_returns.csv`,
`fetch_errors.csv`) осталось в репозитории как законсервированная реализация:
оно покрыто тестами, но в рабочем пути не участвует и не пополняется.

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

Слой 1 — первичные данные и журналы:

| Таблица | Ключ | Роль |
| --- | --- | --- |
| `candles_daily` | `(ticker, class_code, time)` | сырые дневные свечи как их вернул API; `ReplacingMergeTree(fetched_at)` = upsert |
| `universe_catalog` | `(catalog_id, ticker)` | снапшот каталога портфеля, `catalog_id` — контентный хэш |
| `universe_builds` | `catalog_id` | реестр сборок каталога (маркер коммита) |
| `fetch_errors` | append-only | журнал сбоев загрузки, ничего не удаляется |
| `dropped_returns` | `(sample_id, ticker, time)` | отброшенные скачки доходности |

Слой 2 — существующие воспроизводимые снапшоты: `panel_daily`,
`market_daily`, `sample_publications`. Они всегда пересобираются из свечей
слоя 1, никогда из старого снапшота.

Принципы:

- **Окно сбора — константа.** `MARKET_HISTORY_DAYS = 730` — минимум скачивания
  при первой загрузке и при `refresh`. Накопленная история не удаляется и не
  сужается: панель и оценки читают всё, что есть в `candles_daily`.
- **Докачка хвоста.** При каждом сборе для существующей бумаги запрашивается
  `(max_time, now]`; последний бар перекрывается, потому что прошлая запись
  могла быть незакрытой.
- **Degraded top-up.** Сбой докачки при наличии истории — warning и запись в
  `fetch_errors`, но тикер остаётся в панели. Исключение `fetch_error` — только
  когда данных нет вообще.
- **Один писатель снапшота** — сервис `MarketService`: `write_dropped_returns`
  → `publish_sample` → read-back. Обёртка `with_analytics_store` только
  форвардит готовые артефакты в прогон.
- **Read-back.** Аналитика live-прогона работает на фреймах, прочитанных
  обратно из ClickHouse, так что дрейф типов не может изменить результат молча.
- **ClickHouse обязателен для live** и опционален для demo и тестов. Проверка
  ленивая (при сборке сэмпла), поэтому процесс поднимается без сервера, а
  `/api/tickers` в этом случае отвечает `503` с текстом, а не пустым списком.
- `TINVEST_CLICKHOUSE_REQUIRED` больше ни на что не влияет: ошибка ClickHouse
  фатальна по определению.

### Cold start (первый запуск на пустом ClickHouse)

Backfill не делается: ClickHouse стартует пустым, и первый live-прогон сам
скачивает историю.

1. Поднимите ClickHouse и пропишите `TINVEST_CLICKHOUSE_HOST`
   (`docker compose up -d clickhouse` или локальный сервер).
   `ensure_schema` создаст таблицы `0001_initial` и `0002_market_source`.
2. Запустите любой live-прогон (TUI `/run`, HTTP `POST /api/runs` или
   `python -m tinvest.research`). Первый прогон долгий: ~250 тикеров × 2
   запроса (библиотека режет диапазон по годам) плюс пауза между инструментами.
3. Убедитесь, что панель читается из ClickHouse, а `data/processed` не
   появляется. Повторный прогон в тот же день берёт сэмпл из кэша, на следующий
   день — докачивает хвост.
4. Старые файлы `data/processed/*` можно удалить вручную: они больше не
   источник истины. Автоматическая миграция не предусмотрена.

Если `select_included` не включил ни одной бумаги, а каталог непуст, сервис
пишет `warning`: проверьте `min_bars` и полноту истории. Молчаливый пустой
прогон недопустим.

### Legacy-инвентарь

Не участвуют в рабочем пути и не поддерживаются (но остаются покрытыми
тестами): `tinvest.storage`, файловые `build_universe`/`read_universe`/
`included_tickers`/`universe_path`/`fetch_errors_path`/`processed_dir` в
`tinvest.research.universe`, `load_panel`/`dropped_returns_path` в
`tinvest.research.panel`, а также `tinvest.clickhouse.import_parquet`
(ручная legacy-команда). Машинная гарантия — AST guard-тест
`tests/test_no_legacy_file_market_path.py`: он падает, если модуль рабочего
пути импортирует запрещённую пару (модуль-источник, имя).

## Тесты

```bash
cd src/backend
uv run pytest
```

Набор проходит без PostgreSQL и без ClickHouse: юнит-тесты слоя рынка работают
на fake-клиенте, а интеграционные помечены маркерами и без сервера
пропускаются. Интеграционные тесты БД опциональны:

```bash
TINVEST_TEST_DATABASE_URL=postgresql://tinvest:tinvest@localhost:5432/tinvest_test \
uv run pytest -m postgres

TINVEST_TEST_CLICKHOUSE_HOST=localhost \
TINVEST_TEST_CLICKHOUSE_DB=tinvest_test \
uv run pytest -m clickhouse
```
