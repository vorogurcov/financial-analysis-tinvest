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

## Хранение прогонов

Каждый запуск сохраняется на диск до старта и обновляется при смене фазы и
завершении. Запись атомарная (временный файл + `os.replace`), поэтому падение
процесса не оставляет полузаписанный JSON.

```
data/state/runs/
  20261207T124718948575Z_correlation_1a2b3c4d/
    run.json       # params, sample, git, status, summary, charts, message, error
```

`run.json` — источник истины для истории. Большие аналитические таблицы сюда
не пишутся: для них позже будет отдельный адаптер (ClickHouse), а метаданные
прогона останутся компактными и изменяемыми.

Путь можно переопределить переменной `TINVEST_RUNS_DIR`.

### API истории

| Метод | Endpoint | Назначение |
| --- | --- | --- |
| GET | `/api/runs?limit=50&offset=0&experiment=&status=` | История с пагинацией и фильтрами |
| GET | `/api/runs/active` | Активный прогон или `null` |
| GET | `/api/runs/{id}` | Прогон целиком, включая сохранённый результат |

### Слои

`tinvest.execution` выполняет эксперимент и не знает про HTTP;
`tinvest.runs` хранит и обслуживает прогоны; `tinvest.api` — тонкая обвязка
FastAPI. Поэтому будущие TUI и MCP-адаптер смогут вызывать те же
`RunService` и `run_experiment` без второго контура исполнения.

## TUI

```bash
cd src/backend
uv sync --extra tui
uv run tinvest-tui --demo   # без токена, сети и кэша свечей
uv run tinvest-tui          # реальный прогон, токен из .env
```

- Один экран: сайдбар экспериментов, вкладки «Параметры», «Сводка»,
  «Графики», «История» и живой лог.
- Формы строятся из `tinvest.catalog` (`SAMPLE_FIELDS` + `fields`), поэтому
  новая схема в каталоге сразу появляется в TUI.
- Графики — чистые рендереры `ChartSpec → Rich` (`tinvest/tui/render`):
  histogram, bar, grouped_bar, errorbar, boxplot, heatmap, line, dual_line,
  scatter, qq_grid. При узком терминале и большой heatmap используется
  табличный fallback.
- Прогон выполняется через тот же `RunService`, что и API: single-flight,
  фазы, сохранение на диск, восстановление после перезапуска.
- Клавиши: `r` / `Ctrl+R` — запуск, `h` — история, `[` / `]` — графики,
  `F5` — обновить, `Ctrl+L` — очистить лог, `q` — выход.
- `--runs-dir PATH` переопределяет каталог истории; в demo-режиме
  используется `data/state/runs-demo`, чтобы не смешивать с настоящими
  прогонами.
- Headless-тесты: `tests/test_tui_render.py`, `tests/test_tui_app.py`.
