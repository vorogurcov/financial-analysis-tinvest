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
docker compose up --build
```

- UI: <http://127.0.0.1:5173>
- API: <http://127.0.0.1:8000/api/health>
- Swagger: <http://127.0.0.1:8000/docs>

Остановить: `Ctrl+C` или `docker compose down`.

`nginx` во фронтенд-контейнере проксирует `/api` на сервис `backend`, поэтому
из браузера всё ходит на один origin. Скачанные свечи лежат в
`src/backend/data`, который смонтирован в контейнер и переживает пересоздание.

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
| `TINVEST_RESEARCH_MAX_NAMES` | максимум бумаг в выборке |
| `TINVEST_RESEARCH_COMPARE_TICKER` | тикер для сравнения (опционально) |
| `TINVEST_API_HOST` / `TINVEST_API_PORT` | адрес локального uvicorn |
| `TINVEST_CORS_ORIGINS` | origin'ы через запятую для локальной разработки |

В Docker значения `TINVEST_API_HOST=0.0.0.0` и `TINVEST_API_PORT=8000`
задаются в `docker-compose.yml` и переопределяют `.env`.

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
```

Это исследовательский чат: лента результатов, composer и slash-команды.
Чаты (`/new`, `/chats`) хранят свою ленту и контекст, `/run` и `/demo`
запускают эксперимент, `/stop` (или `Ctrl+C`) отменяет прогон, `Ctrl+R` ищет
по чату. Режим вывода (`data`/`charts`) и тема переключаются через `/settings`
и `/theme`; в `data` явный `/charts` показывает графики только до смены режима
или перезапуска. Настройки и чаты лежат рядом с прогонами в `data/state`.

Полный список команд, клавиш и ограничений — в
[`src/backend/README.md`](src/backend/README.md#tui).

## Тесты

```bash
cd src/backend
uv run pytest
```
