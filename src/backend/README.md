# Backend (FastAPI + T-Invest API)

Python-часть проекта: аналитика, загрузка свечей, HTTP API и терминальный
интерфейс (TUI).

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

### Сертификаты T-Bank package index

`t-tech-investments` ставится из `opensource.tbank.ru`, чей TLS-сертификат
выпущен цепочкой `Russian Trusted Root CA` → `Russian Trusted Sub CA (2024)`.
Этих корней нет в публичных trust store (Debian/Mozilla), поэтому в образ
добавлены файлы `docker/certs/*.crt`:

- `russian_trusted_root_ca.crt` — с `gu-st.ru`, действует до 2032 года;
- `russian_trusted_sub_ca_2024.crt` — CA Issuers из AIA листового сертификата
  `opensource.tbank.ru`, действует до 2029 года.

`Dockerfile` кладёт их в `/usr/local/share/ca-certificates/`, запускает
`update-ca-certificates` и выставляет `UV_SYSTEM_CERTS=1`, чтобы `uv` проверял
TLS по системному хранилищу образа, а не по встроенным webpki-корням. Это
настоящая проверка сертификата, а не отключение TLS. При ротации цепочки
обновите файлы в `docker/certs/`.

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

`run.json` — источник истины для файловой истории. Большие аналитические
таблицы сюда не пишутся: для них позже будет отдельный адаптер (ClickHouse), а
метаданные прогона останутся компактными и изменяемыми.

Путь можно переопределить переменной `TINVEST_RUNS_DIR`.

### Хранилище: файл или PostgreSQL

`RunStore` (`tinvest.runs.store`) — шов хранения: `RunService` не знает, куда
именно пишется прогон. Реализаций две, контракт (`save`/`get`/`list`) общий:

- `FileRunStore` — один `run.json` на прогон; работает без БД, используется в
  `--demo`, тестах и как fallback;
- `PostgresRunStore` — таблица `runs` с JSONB-полями; общая история для API и
  TUI, несколько процессов видят записи друг друга сразу.

Выбор задаётся `TINVEST_RUN_STORE` и наличием DSN:

| `TINVEST_RUN_STORE` | DSN задан | Хранилище |
| --- | --- | --- |
| `file` | неважно | файлы |
| `postgres` | нет | ошибка конфигурации |
| `postgres` | да | PostgreSQL |
| `auto` (по умолчанию) | да | PostgreSQL |
| `auto` | нет | файлы |

DSN берётся из `TINVEST_DATABASE_URL`, fallback — `TINVEST_DB_DSN`. Префикс
`postgresql+psycopg://` нормализуется в `postgresql://`. Пароль не попадает в
логи и тексты ошибок.

Подключение ленивое: `PostgresRunStore` не соединяется в конструкторе, поэтому
импорт приложения и `tinvest-tui --demo` не требуют сервера. Схема создаётся
при первой операции; миграции (`tinvest.db.migrations`) версионируются в
`schema_migrations` и применяются под advisory lock, так что два контейнера
могут стартовать одновременно.

Что хранится в БД: только запись прогона (`params`, `sample`, `summary`,
`charts`, `artifacts`, git/owner-метаданные). Свечи, панели и parquet/CSV в
`data/processed` остаются файловыми. Чаты и `tui.json` тоже пока файловые.

#### Запуск с PostgreSQL локально

```bash
cd src/backend
export TINVEST_DATABASE_URL=postgresql://tinvest:tinvest@localhost:5432/tinvest
export TINVEST_RUN_STORE=postgres     # опционально: auto включит БД сам
uv run python -m tinvest.api
```

Без DSN всё продолжает работать на файлах; `TINVEST_RUN_STORE=file` заставляет
файловое хранилище даже при заданном DSN.

#### Docker Compose

Сервис `db` поднимается вместе с backend и ждёт `pg_isready`; backend получает
`TINVEST_DATABASE_URL` и `TINVEST_OWNER_HOST=backend`, а `hostname: backend`
делает владельца прогонов стабильным между перезапусками (иначе `recover()`
считал бы старые прогоны чужими). Пароль и имя БД задаются в корневом `.env`
(см. `.env.example`).

#### Импорт старой истории

Автоматического переноса при старте нет. Файловые прогоны копируются вручную:

```bash
cd src/backend
uv run python -m tinvest.runs.pg_import \
  --runs-dir data/state/runs \
  --database-url postgresql://tinvest:tinvest@localhost:5432/tinvest \
  --dry-run        # затем без --dry-run
```

Существующие записи пропускаются; `--overwrite` заменяет их. Битые `run.json`
пропускаются с предупреждением, как и в истории.

#### Ограничения

- Рыночные данные (свечи, панели, parquet/CSV) в PostgreSQL не пишутся.
- Чаты TUI и `tui.json` остаются файловыми.
- Single-flight прогонов — на процесс. Несколько реплик backend потребуют
  глобальной блокировки (advisory lock или таблица активных прогонов).
- `recover()` при выбранном PostgreSQL (включая `auto` с DSN) считается
  обязательным: ошибка подключения на старте API не проглатывается, в отличие
  от файлового хранилища. В TUI та же ошибка попадает в лог, а не роняет
  приложение.


### API истории

| Метод | Endpoint | Назначение |
| --- | --- | --- |
| GET | `/api/runs?limit=50&offset=0&experiment=&status=` | История с пагинацией и фильтрами |
| GET | `/api/runs/active` | Активный прогон или `null` |
| GET | `/api/runs/{id}` | Прогон целиком, включая сохранённый результат |
| POST | `/api/runs/{id}/cancel` | Кооперативная отмена; `409`, если прогон уже не активен |

`POST /api/runs` принимает необязательное поле `mode` и передаёт его в
`RunService`; без него используется `live`. Демо-исполнитель подключён в TUI,
поэтому для API практический режим — `live`. Статус `canceled` — обычная
строка, поэтому старые клиенты продолжают работать, а новые показывают его
отдельной меткой.

### Слои

`tinvest.execution` выполняет эксперимент и не знает про HTTP;
`tinvest.runs` хранит и обслуживает прогоны; `tinvest.api` — тонкая обвязка
FastAPI. Поэтому будущие TUI и MCP-адаптер смогут вызывать те же
`RunService` и `run_experiment` без второго контура исполнения.

## Хранение аналитических данных (ClickHouse)

Панель и рыночная серия — свойство сэмпла, а не прогона. Поэтому тяжёлые
аналитические таблицы живут отдельно от истории прогонов, в опциональном
ClickHouse, а `RunStore` остаётся компактным и изменяемым.

| Слой | Что хранит | Где |
| --- | --- | --- |
| `runs` | метаданные прогона, `summary`, `charts`, `artifacts` | PostgreSQL или `run.json` |
| `panel_daily` / `market_daily` | снапшот панели и равновзвешенной рыночной серии | ClickHouse |
| parquet/CSV | исходные свечи, universe, панель сборки | `data/` (источник истины v1) |

ClickHouse не является источником истины для панели в v1: parquet остаётся
источником сборки, а ClickHouse — опубликованным снапшотом.

### Включение

Без `TINVEST_CLICKHOUSE_HOST` (или с пустым значением) хранилище отключено:
публикация возвращает пустой список, ошибок нет, приложение и тесты работают
как раньше. Импорт модулей `tinvest.clickhouse` не импортирует драйвер и не
читает env на уровне модуля — клиент ленивый.

Переменные (см. `.env.example`):

| Переменная | По умолчанию | Смысл |
| --- | --- | --- |
| `TINVEST_CLICKHOUSE_HOST` | — | пусто = запись выключена |
| `TINVEST_CLICKHOUSE_PORT` | `8123` | HTTP-порт |
| `TINVEST_CLICKHOUSE_USER` | `default` | пользователь |
| `TINVEST_CLICKHOUSE_PASSWORD` | `""` | пароль, в `repr`/логи не попадает |
| `TINVEST_CLICKHOUSE_DB` | `tinvest` | база, создаётся при первом обращении |
| `TINVEST_CLICKHOUSE_SECURE` | `0` | `1` → HTTPS |
| `TINVEST_CLICKHOUSE_REQUIRED` | `0` | `1` → ошибка публикации роняет прогон |

В Docker сервис `clickhouse` поднимается вместе с остальными, но `depends_on`
для него нет: backend стартует и работает без него, а клиент подключается
лениво. Порт `8123` наружу не публикуется; для DBeaver или
`clickhouse-client` с хоста раскомментируйте `ports` у сервиса `clickhouse`.

### `sample_id` и `sample_publications`

У сэмпла две идентичности:

- `sample_fingerprint` — структурный отпечаток (`sha256:` + 16 hex): тикеры,
  даты, число строк. Пишется в `run.sample_fingerprint` и годится только для
  сверки прогонов.
- `sample_id` — содержательный хеш (`sha256:` + 32 hex) панели и рынка.
  Пишется в префикс `ORDER BY` таблиц и в `sample_publications`.

Публикация идемпотентна по `sample_id`: повторный прогон на том же сэмпле
ничего не вставляет, а `ReplacingMergeTree` схлопывает случайные дубли. Каждый
уникальный по содержимому сэмпл — отдельный снапшот, и старые снапшоты **не
удаляются**: исключённые тикеры и суженные окна не оставляют «мусорных» строк
в активном срезе, а фаза «снапшот на прогон» получается бесплатно.

Активный срез — строка `sample_publications` с максимальным `published_at`
(tie-break — `sample_id`). Никаких мутаций и флага `is_active`.

Пример запроса активного среза:

```sql
SELECT ticker, count() AS days
FROM panel_daily FINAL
WHERE sample_id = (
    SELECT sample_id FROM sample_publications FINAL
    ORDER BY published_at DESC, sample_id DESC LIMIT 1
)
GROUP BY ticker ORDER BY ticker LIMIT 10;
```

`FINAL` обязателен: `ReplacingMergeTree` дедуплицирует только при мерже, а
только что опубликованная строка должна читаться сразу. Запросы из приложения
идут через `tinvest.clickhouse.reader` — он резолвит активный срез, приводит
`NULL → NaN` для `log_return` и возвращает валидированные `PanelFrame` /
`MarketFrame`.

### Публикация и backfill

В live-прогонах API и TUI раннер получает колбэк `on_sample`: сразу после
сборки сэмпла (до аналитики) публикуются `panel_daily` → `market_daily` →
`sample_publications`. Реестр пишется последним и служит commit-маркером. Если
публикация упала, прогон продолжается, а в `artifacts` появляется запись
`status=error`; при `TINVEST_CLICKHOUSE_REQUIRED=1` прогон падает до аналитики.
Демо-раннер не оборачивается и ClickHouse не трогает.

Ручной backfill из parquet (никогда не побочный эффект старта):

```bash
cd src/backend
uv run python -m tinvest.clickhouse.import_parquet --dry-run
uv run python -m tinvest.clickhouse.import_parquet --verify
uv run python -m tinvest.clickhouse.import_parquet --force   # ручной перезалив
```

`--dry-run` печатает `sample_id` и размеры без сети. Повторный импорт того же
содержимого ничего не пишет: тот же контент даёт тот же `sample_id`.
`--verify` сравнивает `count_rows` с длинами панели и рынка и завершается с
кодом 1 при несовпадении.

Автоматической чистки старых снапшотов в v1 нет: `ALTER TABLE … DELETE` —
ручная операция. Тесты ClickHouse помечены `clickhouse`, гоняются только с
отдельной базой и пропускаются без `TINVEST_TEST_CLICKHOUSE_HOST`:

```bash
TINVEST_TEST_CLICKHOUSE_HOST=localhost \
TINVEST_TEST_CLICKHOUSE_USER=tinvest \
TINVEST_TEST_CLICKHOUSE_PASSWORD=tinvest \
TINVEST_TEST_CLICKHOUSE_DB=tinvest_test \
uv run pytest -m clickhouse
```

## TUI

```bash
cd src/backend
uv sync --extra tui
uv run tinvest-tui --demo   # синтетика: без токена, сети и кэша свечей
uv run tinvest-tui          # реальный прогон, токен из .env
uv run tinvest-tui --chat <id> --runs-dir PATH
uv run tinvest-tui --store postgres \
  --database-url postgresql://tinvest:tinvest@localhost:5432/tinvest
```

`--demo` всегда пишет прогоны в файлы, даже если DSN задан: демо не должно
зависеть от сервера. Без флага `--store` не-demo режим читает
`TINVEST_RUN_STORE` (по умолчанию `auto`). `--runs-dir` по-прежнему задаёт
каталог для файловых прогонов, а чаты и настройки остаются в его родителе,
даже когда сами прогоны ушли в PostgreSQL.

TUI — терминальный исследовательский чат: вертикальная лента, один composer и
slash-команды. Результаты встраиваются в ленту карточкой прогона; отдельного
Workbench, вкладок и Run Viewer нет.

### Чаты

Чат — именованная исследовательская сессия со своей лентой и контекстом
(эксперимент, выборка, параметры). Прогоны сохраняются в общий run store, а
чат хранит только `run_id`; удалённый прогон показывается заглушкой.

```
data/state/
  runs/<timestamp>_<experiment>_<id>/run.json
  chats/<uuid>.json          # лента, контекст, история команд
  portfolios/default.json    # канонический портфель из 15 тикеров
  portfolios/<id>.json       # остальные портфели
  tui.json                   # тема, режим вывода, последний чат
```

`--runs-dir PATH` сдвигает весь state-каталог: чаты и настройки лежат в
`PATH.parent`, рядом с прогонами. `--demo` не создаёт отдельный каталог — demo
и live прогоны различаются полем `Run.mode` в `run.json`.

### Команды

| Команда | Назначение |
| --- | --- |
| `/new [name]`, `/chats`, `/rename <name>` | Чаты: создать, переключить, переименовать |
| `/portfolios` | Пикер портфелей: переключение, создание, имя, состав, удаление двойным `d` |
| `/portfolio [show\|use\|new\|edit\|rename\|add\|remove] …` | Активный портфель: показать, переключить, создать, изменить состав |
| `/experiment [id]` | Пикер экспериментов с описаниями или прямой выбор |
| `/volume`, `/correlation`, … | Прямой выбор эксперимента (запуск — отдельно) |
| `/params [show\|reset\|set k v]`, `/set k v` | Параметры из `FieldSpec` |
| `/run [id]`, `/demo [id]` | Live- или demo-прогон текущего эксперимента |
| `/stop` (`/cancel`) | Кооперативная отмена активного прогона |
| `/history [--experiment ID] [--status STATUS] [--mode live\|demo]` | История; `Enter` вставляет прогон в ленту |
| `/open <id>`, `/clone <id>`, `/summary`, `/charts` | Вставить прогон, его сводку или графики |
| `/settings [output data\|charts]`, `/theme [name\|status]` | Настройки и темы |
| `/search [query]`, `/log [clear]`, `/status`, `/doctor`, `/help`, `/quit` | Поиск, лог, состояние, справка, выход |

Строка без `/` — заметка в журнал, а не команда. Неизвестная команда даёт
ошибку с подсказкой (`/ran` → `/run`) и не запускает ничего.

### Портфели

Портфель — именованный набор тикеров, по которому идёт прогон. Чат хранит
`portfolio_id`; прогон фиксирует снимок в `run.sample.portfolio`, поэтому
правка или удаление портфеля не меняет историю, а `/clone` переносит портфель
в чат. При первом запуске создаётся `default` из 15 бумаг и защищён от
удаления, переименования и правки состава (файл самовосстанавливается).
Пустой портфель и пустой кортеж тикеров запрещены, кап — 500 имён.

Режима «весь рынок» больше нет: `research __main__` собирает выборку по
`default`, а `TINVEST_RESEARCH_MAX_NAMES` не читается. Эксперименты
`correlation`, `hypotheses` и `vol_forecast` рассчитаны на кросс-секцию
(20/15/40 имён): на меньшем портфеле они выполняются, но пишут жёлтое
предупреждение в `/log` и в карточку прогона о менее надёжных результатах.

Известное ограничение: `data/processed/universe.parquet` общий на проект, и
при одновременных прогонах разных портфелей из TUI и API побеждает последний
собравший. Аналитика от этого не страдает (панель строится из свежесобранного
каталога), но `/api/tickers`, `import_parquet` и `research __main__` видят
последний каталог.

### Клавиши

| Клавиша | Действие |
| --- | --- |
| `Enter` | Выполнить команду, добавить заметку, подтвердить выбор |
| `Tab` | Дополнить команду/аргумент (палитра до 5 строк с описанием справа) |
| `↑`/`↓` | Палитра; при пустом composer — история команд |
| `Esc` | Закрыть модалку, палитру, очистить composer (прогон не отменяет) |
| `Ctrl+R` | Поиск по текущему чату и истории команд; после перехода `n`/`N` |
| `Ctrl+C` | Отменить прогон; иначе очистить composer; на пустом — двойное нажатие = выход |
| `Ctrl+Q` | Выход (при активном прогоне — подтверждение) |
| `Ctrl+L` / `Ctrl+O` | Перерисовать экран / открыть лог |
| `PgUp`/`PgDn`, колесо мыши | Прокрутка ленты и модалок |

### Режимы вывода и темы

- `data` — карточка прогона и сводка/коэффициенты без автоматических графиков.
  Явный `/charts` показывает их только на текущую сессию — до смены режима или
  перезапуска; сохранение `data` в `/settings` сбрасывает этот показ. Флаг
  `charts`, оставшийся в `data` старых записей чата, игнорируется.
- `charts` — то же плюс все графики прогона в ленте (высота ограничена).
- Режим переключается на лету и перерисовывает уже показанные результаты.
- Темы — нативные Textual `Theme`: `dark`, `light`, `ansi-dark`, `ansi-light`
  (плюс остальные встроенные). Приоритет: `TINVEST_TUI_THEME` → `tui.json` →
  `dark`.

### Отмена

Отмена кооперативная: `CancelToken` проверяется на чекпоинтах (между фазами,
по тикеру, по окну корреляции, перед графиком). Длинный вызов numpy/scipy/HTTP
не прерывается мгновенно; UI честно пишет «останавливаю после текущего шага»,
а прогон получает статус `canceled` без traceback. Выход из приложения не
убивает поток: при следующем `recover()` прогон помечается прерванным.

### Ограничения v1

- В ленте — `summary`/коэффициенты; полные аналитические таблицы не
  сохраняются в `run.json` и не имеют табличного браузера.
- Поиск идёт по тексту записей и сохранённому summary, но не по пикселям
  графиков.
- Клики мышью не обязательны: работает только колесо; выделение текста может
  требовать `Shift`.
- `TINVEST_ASCII` переключает иконки и графики на ASCII, `NO_COLOR` — цвета
  графиков.

### Тесты

```bash
uv run pytest
```

Тесты герметичны: autouse-фикстура в `tests/conftest.py` выставляет
`TINVEST_RUN_STORE=file` и убирает DSN, поэтому весь набор проходит без
PostgreSQL. Интеграционные тесты помечены `postgres` и запускаются только с
отдельной тестовой базой:

```bash
TINVEST_TEST_DATABASE_URL=postgresql://tinvest:tinvest@localhost:5432/tinvest_test \
uv run pytest -m postgres
```

`tests/test_store_contract.py` гоняет один и тот же контракт для обоих
хранилищ, `tests/test_runs_postgres.py` — жизненный цикл прогона и `recover()`.

`tests/test_tui_app.py` — headless Textual (чат, команды, прогоны, отмена,
поиск, 80×24), `tests/test_tui_commands.py` — реестр/парсер/completion,
`tests/test_runs_cancel.py` — отмена и режимы, `tests/test_tui_render.py` —
рендереры графиков и сводок.
