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

`run.json` — источник истины для файловой истории. Рыночные данные сюда не
пишутся: они живут в ClickHouse (см. ниже), а метаданные прогона остаются
компактными и изменяемыми.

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
`charts`, `artifacts`, git/owner-метаданные). Свечи, каталог и панели в БД не
пишутся — они в ClickHouse. Чаты, портфели и `tui.json` остаются файловыми.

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

## Рыночные данные (ClickHouse)

ClickHouse — **единственный источник истины** для рыночных данных. Файловые
`data/processed/*.parquet`, `universe.parquet`, `dropped_returns.csv` и
`fetch_errors.csv` остались в коде как законсервированная реализация: они
покрыты тестами, но рабочий путь их не читает и не пишет.

`RunStore` при этом остаётся компактным и изменяемым: он хранит только запись
прогона, а тяжёлые данные — в ClickHouse.

| Слой | Что хранит | Где |
| --- | --- | --- |
| `runs` | метаданные прогона, `summary`, `charts`, `artifacts` | PostgreSQL или `run.json` |
| `candles_daily` | сырые дневные свечи, `(ticker, class_code, time)` | ClickHouse (слой 1, истина) |
| `universe_catalog` / `universe_builds` | снапшоты каталога портфеля и реестр сборок | ClickHouse (слой 1) |
| `fetch_errors` / `dropped_returns` | журналы сбоев загрузки и отброшенных доходностей | ClickHouse (слой 1) |
| `panel_daily` / `market_daily` / `sample_publications` | воспроизводимые снимки панели и рынка | ClickHouse (слой 2) |

Порядок одного live-прогона: `market.ingest` докачивает свечи → `MarketService`
собирает каталог и панель из прочитанных из ClickHouse свечей → `publish_sample`
пишет снимок → фреймы читаются обратно (`reader.read_panel` / `read_market`) и
только после этого попадают в аналитику. Единственный писатель снимка — сервис;
обёртка `with_analytics_store` только форвардит артефакты в прогон.

Схема: `0001_initial` (снимки) и `0002_market_source` (свечи, каталог,
журналы). Миграции идемпотентны и применяются при первой сборке.

### Включение

ClickHouse обязателен для live-сбора: пустой `TINVEST_CLICKHOUSE_HOST` — это
ошибка с понятным текстом при сборке сэмпла и `503` на `/api/tickers`, а не
пустой результат. Demo TUI, API и юнит-тесты работают без сервера, потому что
настройки читаются лениво и драйвер не импортируется на уровне модуля.

Переменные (см. `.env.example`):

| Переменная | По умолчанию | Смысл |
| --- | --- | --- |
| `TINVEST_CLICKHOUSE_HOST` | — | обязателен для live; пусто = live недоступен |
| `TINVEST_CLICKHOUSE_PORT` | `8123` | HTTP-порт |
| `TINVEST_CLICKHOUSE_USER` | `default` | пользователь |
| `TINVEST_CLICKHOUSE_PASSWORD` | `""` | пароль, в `repr`/логи не попадает |
| `TINVEST_CLICKHOUSE_DB` | `tinvest` | база, создаётся при первом обращении |
| `TINVEST_CLICKHOUSE_SECURE` | `0` | `1` → HTTPS |
| `TINVEST_CLICKHOUSE_REQUIRED` | `0` | legacy, игнорируется: ошибка ClickHouse фатальна |

В Docker сервис `clickhouse` поднимается вместе с остальными, а `backend` ждёт
его healthcheck. Порт `8123` наружу не публикуется; для DBeaver или
`clickhouse-client` с хоста раскомментируйте `ports` у сервиса `clickhouse`.

### Окно сбора и докачка

`MARKET_HISTORY_DAYS = 730` — константа: столько качается для бумаги без
истории (и при `refresh=True`). Это минимум, не потолок: накопленная история не
удаляется и не сужается, панель и оценки читают всё, что есть в `candles_daily`.

- существующая бумага докачивает `(max_time, now]`, последний бар перекрывается
  (он мог быть незакрытым);
- сбой докачки при наличии истории — degraded: warning в лог, запись в
  `fetch_errors`, бумага остаётся в панели; `fetch_error` — только когда данных
  нет вообще;
- `refresh` перезагружает окно, но не сужает историю;
- если в каталог не попала ни одна бумага, сервис пишет warning: молчаливый
  пустой прогон недопустим.

### `sample_id`, `catalog_id` и реестры

- `sample_fingerprint` — структурный отпечаток (`sha256:` + 16 hex): тикеры,
  даты, число строк. Только для сверки прогонов.
- `sample_id` — содержательный хеш панели и рынка (`sha256:` + 32 hex). Снимок
  идемпотентен по нему: повторный прогон ничего не вставляет, а
  `ReplacingMergeTree` схлопывает случайные дубли.
- `catalog_id` — тот же приём для каталога: повторная сборка идентичного
  каталога не плодит записи в `universe_builds`.

Активный срез — строка `sample_publications` с максимальным `published_at`
(tie-break — `sample_id`). Все чтения идут с `FINAL`: `ReplacingMergeTree`
дедуплицирует только при мерже, а только что записанная строка должна читаться
сразу.

Пример запроса из ClickHouse:

```sql
SELECT ticker, count() AS days
FROM panel_daily FINAL
WHERE sample_id = (
    SELECT sample_id FROM sample_publications FINAL
    ORDER BY published_at DESC, sample_id DESC LIMIT 1
)
GROUP BY ticker ORDER BY ticker LIMIT 10;

SELECT time, close, volume
FROM candles_daily FINAL
WHERE ticker = 'SBER' AND class_code = 'TQBR'
ORDER BY time;
```

### Cold start

Backfill не делается: ClickHouse стартует пустым, и первый live-прогон сам
скачивает два года истории. Это ожидаемо долго (сотни запросов к API плюс
пауза между инструментами), последующие прогоны докачивают только хвост, а
повторный прогон в тот же день берёт сэмпл из кэша (`SampleKey.as_of`).
`data/processed` при этом не создаётся; старые файлы можно удалить вручную.

### Legacy-инвентарь

`tinvest.storage`, файловые `build_universe`/`read_universe`/`included_tickers`/
`universe_path`/`fetch_errors_path`/`processed_dir` в `tinvest.research.universe`,
`load_panel`/`dropped_returns_path` в `tinvest.research.panel` и ручная команда
`tinvest.clickhouse.import_parquet` остаются в репозитории, покрыты тестами и не
участвуют в рабочем пути. Гарантию даёт AST guard-тест
`tests/test_no_legacy_file_market_path.py`.

Тесты ClickHouse помечены `clickhouse`, гоняются только с отдельной базой и
пропускаются без `TINVEST_TEST_CLICKHOUSE_HOST`:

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

Каталог хранится снапшотами по `catalog_id`, поэтому одновременные прогоны
разных портфелей из TUI и API больше не перетирают друг друга: `/api/tickers`
показывает включённые бумаги последней сборки, `research __main__` работает по
своему каталогу, а старые снапшоты остаются в ClickHouse.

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
