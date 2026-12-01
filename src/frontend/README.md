# Frontend (React + Vite + ECharts)

Веб-интерфейс для экспериментов: выбор параметров, запуск прогонов и
интерактивные графики.

## Локальная разработка

```bash
cp .env.example .env
npm install
npm run dev          # http://127.0.0.1:5173
```

Vite проксирует `/api` на `VITE_API_PROXY_TARGET` (по умолчанию
`http://127.0.0.1:8000`). Backend при этом запускается отдельно из
`src/backend`.

## Docker

Образ собирается в два этапа: `vite build`, затем раздача статики через
`nginx`. Nginx проксирует `/api` на backend; адрес задаётся переменными
`BACKEND_HOST` и `BACKEND_PORT` (см. `.env.example`, в Docker это сервис
`backend:8000`).

```bash
docker build -t tinvest-frontend .
```

Из корня репозитория: `docker compose up frontend` (UI на
<http://127.0.0.1:5173>).

## Скрипты

- `npm run dev` — dev-сервер Vite;
- `npm run build` — type-check и production-сборка в `dist/`;
- `npm run preview` — просмотр собранной версии;
- `npm run lint` — oxlint.
