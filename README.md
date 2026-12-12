# Tinvest

Финансовая аналитика российского рынка на основе T-Invest API.

## Структура

```
.
├── docker-compose.yml
├── src
│   ├── backend/          # FastAPI + аналитика (Python 3.12, uv)
│   │   ├── Dockerfile
│   │   ├── .env.example
│   │   ├── tinvest/
│   │   └── tests/
│   └── frontend/         # React + Vite + ECharts
│       ├── Dockerfile
│       ├── nginx.conf.template
│       └── .env.example
├── plans/
└── ...
```

Бэкенд и фронтенд — самостоятельные проекты со своими `.env`, Dockerfile'ами и
зависимостями. Корневой `docker-compose.yml` связывает их.

## Быстрый старт (Docker)

Нужны Docker и Docker Compose v2.

```bash
cp src/backend/.env.example src/backend/.env     # затем вписать TINVEST_TOKEN
cp src/frontend/.env.example src/frontend/.env
cp .env.example .env                             # пароль PostgreSQL для compose
docker compose up --build
```

- UI: <http://127.0.0.1:5173>
- API: <http://127.0.0.1:8000/api/health>
- Swagger: <http://127.0.0.1:8000/docs>

`docker compose` поднимает четыре сервиса: `db` (PostgreSQL 16),
`clickhouse` (аналитическое хранилище), `backend` и `frontend`. Backend
стартует только после `pg_isready` и по умолчанию пишет историю прогонов в БД
(`TINVEST_RUN_STORE=postgres`). Порт БД наружу не публикуется — он нужен с
хоста только для `pg_import`/psql, и тогда его можно раскомментировать в
`docker-compose.yml`.

Остановить: `Ctrl+C` или `docker compose down` (данные БД остаются в volume
`pgdata`; `docker compose down -v` удаляет и их).

`nginx` во фронтенд-контейнере проксирует `/api` на сервис `backend`, поэтому
из браузера всё ходит на один origin. Скачанные свечи лежат в
`src/backend/data`, который смонтирован в контейнер и переживает пересоздание;
в PostgreSQL они не попадают.

Аналитические снимки панели (`panel_daily`, `market_daily`) публикуются в
ClickHouse и живут отдельно от истории прогонов; подробности, переменные и
SQL — в разделе
[«Хранение аналитических данных»](src/backend/README.md#хранение-аналитических-данных-clickhouse).
Без `TINVEST_CLICKHOUSE_HOST` публикация отключена и стек работает как раньше.
HTTP-порт `8123` наружу не публикуется — он нужен с хоста только для DBeaver
или `clickhouse-client`, и тогда его можно раскомментировать в
`docker-compose.yml`.

Чтобы вернуться к файловой истории без БД, задайте `TINVEST_RUN_STORE=file`
в корневом `.env` (или уберите `TINVEST_DATABASE_URL` из окружения backend).

### Запуск по отдельности

```bash
docker compose up --build backend    # только API, :8000
docker compose up --build frontend   # только UI, :5173
```

Каждый сервис читает собственный env-файл: `src/backend/.env` и
`src/frontend/.env`.

## Переменные окружения

### Backend — `src/backend/.env`

| Переменная | Назначение |
| --- | --- |
| `TINVEST_TOKEN` | токен T-Invest API (обязателен) |
| `TINVEST_RESEARCH_LOOKBACK_DAYS` | глубина истории по умолчанию |
| `TINVEST_RESEARCH_COMPARE_TICKER` | тикер для сравнения (опционально) |
| `TINVEST_API_HOST` / `TINVEST_API_PORT` | адрес локального uvicorn |
| `TINVEST_CORS_ORIGINS` | origin'ы через запятую для локальной разработки |
| `TINVEST_RUN_STORE` | хранилище истории: `auto` / `file` / `postgres` |
| `TINVEST_DATABASE_URL` | PostgreSQL DSN (fallback: `TINVEST_DB_DSN`) |
| `TINVEST_RUNS_DIR` | каталог файловой истории (по умолчанию `data/state/runs`) |
| `TINVEST_OWNER_HOST` | стабильный владелец прогонов (в Docker — `backend`) |
| `TINVEST_CLICKHOUSE_HOST` | хост ClickHouse; пусто = публикация выключена |
| `TINVEST_CLICKHOUSE_DB` / `TINVEST_CLICKHOUSE_USER` / `TINVEST_CLICKHOUSE_PASSWORD` | база и доступ к ClickHouse |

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

### Frontend — `src/frontend/.env`

| Переменная | Назначение |
| --- | --- |
| `VITE_DEV_HOST` / `VITE_DEV_PORT` | адрес dev-сервера Vite |
| `VITE_API_PROXY_TARGET` | куда Vite проксирует `/api` локально |
| `BACKEND_HOST` / `BACKEND_PORT` | адрес backend для nginx внутри Docker |

## Локальная разработка без Docker

### Backend

```bash
cd src/backend
cp .env.example .env
uv sync
uv run python -m tinvest.api     # http://127.0.0.1:8000
```

### Frontend

```bash
cd src/frontend
cp .env.example .env
npm install
npm run dev                      # http://127.0.0.1:5173
```

Vite проксирует `/api` на `VITE_API_PROXY_TARGET` (по умолчанию
`http://127.0.0.1:8000`).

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
по чату. Режим вывода (`data`/`charts`) и тема переключаются через `/settings`
и `/theme`; в `data` явный `/charts` показывает графики только до смены режима
или перезапуска. Настройки и чаты лежат рядом с прогонами в `data/state`.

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

## Тесты

```bash
cd src/backend
uv run pytest
```

Набор проходит без PostgreSQL. Интеграционные тесты БД опциональны:

```bash
TINVEST_TEST_DATABASE_URL=postgresql://tinvest:tinvest@localhost:5432/tinvest_test \
uv run pytest -m postgres
```
