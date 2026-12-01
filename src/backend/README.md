# Backend (FastAPI + T-Invest API)

Python-часть проекта: аналитика, загрузка свечей и HTTP API для веб-интерфейса.

## Локальный запуск

```bash
cd src/backend
cp .env.example .env           # один раз, затем вписать TINVEST_TOKEN
uv sync
uv run python -m tinvest.api    # http://127.0.0.1:8000
```

## Docker

Собирается из этого каталога:

```bash
docker build -t tinvest-backend .
```

Из корня репозитория сервис поднимается через `docker compose up backend`.

## Переменные окружения

Читаются из `src/backend/.env` (локально) или из `env_file` в `docker-compose.yml`.
См. `.env.example`.
