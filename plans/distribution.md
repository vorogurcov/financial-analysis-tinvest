# Дистрибутив `tinvest` для Linux x86_64 — v2 (user-mode, без root)

Документ для реализующего агента. Заменяет v1 целиком: системная установка (`/opt`, `/etc`,
`/var`, systemd, пользователь `tinvest`, kiosk-юнит TUI) **отменена**. Всё остальное — пины,
офлайн-wheelhouse, seed, source-layout приложения — сохранено.

Главный сценарий, под который всё подгоняется:

```text
распаковал архив → ./install.sh (без sudo) → tinvest → TUI в консоли
```

Ни root, ни `su`/`usermod`, ни systemd, ни правки системных конфигов, ни сети.

---

## 0. Что изменилось против v1

| Было (v1) | Стало (v2) | Почему |
|---|---|---|
| root, `/opt/tinvest`, `/etc/tinvest`, `/var/lib/tinvest` | `~/.local/opt/tinvest`, `~/.local/share/tinvest`, `~/.config/tinvest` | пользователь не должен менять права и быть root |
| systemd: `tinvest-postgres/clickhouse/api.service`, `tinvest.target` | нет systemd вообще; сервисы поднимает лаунчер по требованию | TUI интерактивный, автозапуск после перезагрузки не нужен |
| `tinvest-tui@.service` (kiosk на tty8) | **удалено** | киоск не нужен, только вред |
| системный пользователь `tinvest`, `usermod -aG tinvest` | не нужен: всё под своим пользователем | нет групп/прав — нет проблемы доступа |
| `/usr/local/bin/*` симлинки | `~/.local/bin/tinvest` (один бинарь, подкоманды) | без root |
| tmpfiles.d, `/run/tinvest` | `$DATA/run` (сокет PG), pid-файлы рядом | /run системный, нам не принадлежит |
| `uv sync --offline --find-links` | готовый `.venv` в архиве + fixup + офлайн-bootstrap как fallback | резолвер офлайн ненадёжен, см. §4 |
| `uv_build` и `t-tech-investments` в wheelhouse обязательны | `uv_build` не нужен; `t-tech-investments` нужен | проект не устанавливается как пакет, запуск через `python -m` |
| `tinvestctl backup/restore`, `pg_dump -Fc` | **удалено из scope** | бэкап не нужен |
| distro на каждый push в develop | только `push: master` (+ `workflow_dispatch`) | develop не дистрибутивим |
| порты 8000/8123/9000/5432 | 18000/18123/19000/15432 | на дев-машине эти порты заняты docker compose |

---

## 1. Решения (v2)

| # | Решение | Обоснование |
|---|---|---|
| D1 | App ставится **исходниками** в `$PREFIX/app/` (`pyproject.toml`, `uv.lock`, `tinvest/`), `.venv` рядом | `project_root()` в `tinvest/common/paths.py` ищет предка с `pyproject.toml` **и** `tinvest/` → `$PREFIX/app`; ноль изменений в коде |
| D2 | Полностью офлайн: все колёса в архиве | целевая машина без доступа к PyPI и к приватному индексу T-Bank |
| D3 | Python — python-build-standalone (install_only), uv — бинарь **0.13.9** (как в `Dockerfile`) | портативность, пины, совпадение с Docker-сборкой |
| D4 | ClickHouse — один официальный статический бинарь **25.8 LTS** (`server`+`client`+`local` в одном файле) | совпадает с `docker-compose.yml`; один файл в vendor |
| D5 | PostgreSQL **16 — сборка из исходников в CI**, минимальная (`--without-*`), `vendor/postgres/{bin,lib,share}` | zonky/EDB тянут лишние `.so`; своя сборка = только glibc |
| D6 | Seed = ClickHouse-дамп (`FORMAT Native`, gzip) по портфелю `default` (15 тикеров): слой 1 + слой 2 + журналы + `ch_schema_migrations`; PostgreSQL — пустая схема (миграции сами) | «дефолтный портфель» должен работать без токена и без сети |
| D7 | Seed коммитится в репо (`packaging/portable/seed/`), CI освежает по `workflow_dispatch` при наличии секрета | в CI нет доступа к локальным томам; дефолт детерминирован |
| D8 | **default — PostgreSQL** (`TINVEST_RUN_STORE=postgres`), `--no-postgres` → `TINVEST_RUN_STORE=file` | PG — тестированный путь продукта; флаг — для машин, где initdb/демон неудобны |
| D9 | Каталоги: `$PREFIX` (код, неизменяем), `$DATA` (данные), `$ETC` (конфиг), `$BIN` (`~/.local/bin/tinvest`) | обновление заменяет `$PREFIX`, данные и пароли остаются |
| D10 | Данные вне `$PREFIX` через симлинки `app/.env`, `app/data`, `app/tinvest/results` | `project_root()/data/state` и `results_root()` не меняем |
| D11 | Секреты генерируются `install.sh`, лежат в `$ETC/config.env` (0600) | один источник правды для dotenv; `$PREFIX` не секретен |
| D12 | Запуск: `tinvest` поднимает PG (если включён) и CH, применяет миграции CH, `exec python -m tinvest.tui.cli`; seed импортируется только `install.sh`/`tinvest reseed` | «распаковал → запустил», один бинарь, без демонизации в системе |
| D13 | Требования: x86_64, glibc ≥ 2.28, bash, coreutils; **без root и без systemd** | glibc-пол колёс: pyarrow 26 существует только как `manylinux_2_28` |

---

## 2. Layout

### 2.1. Архив `tinvest-linux-x86_64/`

```text
tinvest-linux-x86_64/
├── README_INSTALL.md
├── install.sh
├── uninstall.sh
├── lib/common.sh                  # log/die/render/wait_for/genpass/preflight
├── bin/
│   └── tinvest                    # единственная точка входа (подкоманды, §6)
├── app/                           # = src/backend без tests/, data/, docker/, .env
│   ├── pyproject.toml, uv.lock, .python-version, README.md   # README указан в pyproject.readme
│   ├── .venv/                     # ГОТОВОЕ окружение из CI (см. §4)
│   └── tinvest/…
├── runtime/                       # python-build-standalone install_only
│   └── bin/python3.12, bin/uv, lib/…
├── vendor/
│   ├── clickhouse                 # статический бинарь 25.8 LTS
│   ├── postgres/{bin,lib,share}/  # share/ обязателен для initdb
│   ├── wheels/                    # ВСЕ колёса cp312/manylinux + t-tech-investments
│   ├── lib/libgomp.so.1           # OpenMP для sklearn/scipy
│   ├── certs/*.crt                # Russian Trusted Root/Sub CA (уже в репо)
│   └── LICENSES/                  # генерируется из dist-info колёс, не руками
├── share/
│   ├── requirements.txt           # uv export с хэшами (для bootstrap-fallback)
│   ├── paths.conf                 # рендерится install.sh: PREFIX/DATA/ETC
│   ├── seed/
│   │   ├── manifest.json
│   │   └── clickhouse/*.native.gz
│   └── templates/                 # config.env, CH config/users, PG conf/hba
└── dist-info/
    ├── manifest.json              # версии, commit, built_at, sha256, seed-инфо
    └── SHA256SUMS
```

### 2.2. Установленное дерево

```text
~/.local/opt/tinvest/              # $PREFIX — код, runtime, vendor (заменяется при обновлении)
  app/.venv/                       # готовое окружение (fixup, см. §4)
  app/.env -> ~/.config/tinvest/config.env
  app/data -> ~/.local/share/tinvest/app-data
  app/tinvest/results -> ~/.local/share/tinvest/app-data/results
  share/paths.conf                 # PREFIX/DATA/ETC для лаунчера
~/.config/tinvest/                 # $ETC 0700
  config.env                       # 0600, секреты
  ca-bundle.crt, clickhouse/{config.xml,users.xml}, postgres/{postgresql.conf,pg_hba.conf}
~/.local/share/tinvest/            # $DATA 0700
  clickhouse/{data,tmp,logs,user_files,format_schemas}
  postgres/data/                   # 0700
  app-data/state/{runs,chats,portfolios,tui.json}
  app-data/results/
  logs/{install.log,postgres.log,clickhouse.log}
  run/                             # unix-socket PG
~/.local/bin/tinvest -> ~/.local/opt/tinvest/bin/tinvest
```

Флаги `--prefix/--data-dir/--etc-dir/--bin-dir` переопределяют любой из базовых каталогов.

**Ключевой трюк** (проверено по `tinvest/common/paths.py`): при source-layout `app/tinvest/common/paths.py`
предок `app/` содержит `pyproject.toml` и `tinvest/` ⇒ `project_root() = $PREFIX/app`; `results_root()`
= `$PREFIX/app/tinvest/results`. Симлинки уводят запись в `$DATA`, код не меняется.
`TINVEST_OWNER_HOST` в `config.env` **не задаём**: по умолчанию `socket.gethostname()`, стабилен между
рестартами; если задавать — ровно `hostname`, не `hostname -s`.

---

## 3. Компоненты: источники и пины

| Компонент | Источник | Пин | Проверка |
|---|---|---|---|
| Python 3.12 | `astral-sh/python-build-standalone`, `cpython-3.12.*-x86_64-unknown-linux-gnu-install_only.tar.gz` | точный release в env workflow | sha256 |
| uv | `astral-sh/uv`, `uv-x86_64-unknown-linux-gnu.tar.gz` | **0.13.9** | sha256 |
| ClickHouse | `ClickHouse/ClickHouse`, `clickhouse-common-static-25.8.<p>-lts-amd64.tgz` | 25.8 LTS | sha256; `clickhouse local --query "SELECT version()"` |
| PostgreSQL | `postgresql-16.<p>.tar.bz2` с postgresql.org, сборка в `almalinux:8` (glibc 2.28) | 16.x последний патч | sha256 тарбола |
| libgomp.so.1 | `apt-get download libgomp1` (ubuntu-22.04) + `dpkg-deb -x` | версия донора | sha256 |
| Колёса | `uv export` из lock + `pip download` | lock | sha256 каждого файла в `SHA256SUMS` |
| CA | `src/backend/docker/certs/*.crt` | git | сверка с репо |

Сборка PG (бэкап не нужен ⇒ zlib не нужен; `pg_dump -Fc` при этом недоступен — это осознанно):

```bash
./configure --prefix="$STAGE/vendor/postgres" \
  --without-icu --without-readline --without-zlib --without-lz4 --without-zstd \
  --without-openssl --without-libxml --without-libxslt --disable-nls
make -j"$(nproc)" && make install && strip "$STAGE"/vendor/postgres/bin/*
```

SCRAM-SHA-256 работает без OpenSSL; TLS не нужен (только 127.0.0.1).

**Wheelhouse — что критично:**
- `t-tech-investments` — с приватного индекса; в CI-джобе поставить российские CA в системный trust store образа и качать через `uv`/`pip` с `SSL_CERT_FILE` (у `pip` нет `--native-tls`, не путать);
- `textual` (extra `tui`) — обязательно; dev-группу — нет;
- `uv_build` — **не нужен** (проект не ставим как пакет, только зависимости);
- теги: `manylinux_2_28_x86_64`, `manylinux_2_17_x86_64`, `manylinux2014_x86_64`, abi `cp312/abi3/none`, `py3-none-any`.

**Лицензия `t-tech-investments`** на редистрибуцию колеса в публичном Release — открытый вопрос,
проверить до первой публикации (осталось из v1).

---

## 4. Python-окружение: готовый venv + fixup, bootstrap как fallback

Проверено вживую (uv 0.13.9): `uv venv --relocatable` **не** переносит venv, если переезжает и
базовый интерпретатор — в `bin/python` остаётся абсолютный симлинк, в `pyvenv.cfg` — абсолютный `home`.
Но venv чинится двумя командами, после чего работает из любого каталога:

```bash
ln -sfn ../../../runtime/bin/python3.12 "$PREFIX/app/.venv/bin/python"   # из app/.venv/bin → $PREFIX/runtime/bin
sed -i "s|^home = .*|home = $PREFIX/runtime/bin|" "$PREFIX/app/.venv/pyvenv.cfg"
"$PREFIX/app/.venv/bin/python" -c "import tinvest, sklearn, textual"   # проверка
```

`install.sh` делает это **сам** (пользователь ничего не чинит) и при неудачной проверке уходит
в офлайн-bootstrap:

```bash
cd "$PREFIX/app"
UV_CACHE_DIR="$PREFIX/.uv-cache" UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy \
  "$PREFIX/runtime/bin/uv" venv --python "$PREFIX/runtime/bin/python3.12" .venv
UV_CACHE_DIR="$PREFIX/.uv-cache" \
  "$PREFIX/runtime/bin/uv" pip install --python .venv/bin/python \
    --no-index --find-links "$PREFIX/vendor/wheels" --require-hashes -r "$PREFIX/share/requirements.txt"
```

Правила:
- Консольные скрипты venv (`bin/uvicorn`, `bin/tinvest-api`) не используются — только `python -m …`,
  поэтому абсолютные shebang после переезда неважны. Это же снимает необходимость в `uv_build`.
- `--require-hashes` + хэши из `uv export` = офлайн-проверка целостности.
- `UV_CACHE_DIR` — внутри `$PREFIX`, чтобы не мусорить в `~/.cache`.

---

## 5. Дефолтный набор данных (seed)

Состав: `candles_daily`, `universe_catalog`, `universe_builds`, `fetch_errors`, `dropped_returns`,
`panel_daily`, `market_daily`, `sample_publications`, `ch_schema_migrations` — по последнему сэмплу
портфеля `default` (15 тикеров, окно `MARKET_HISTORY_DAYS=730`). Ожидаемый объём — единицы МБ gzip.

Формат: `SELECT … FROM <t> FINAL FORMAT Native` → gzip. Native сохраняет `DateTime64(3,'UTC')`,
`LowCardinality`, `Nullable`, `Array`, `Bool` без дрейфа типов.

`manifest.json` (обязательные поля):

```json
{
  "doc": "seed",
  "app_version": "0.1.0",
  "ch_schema_version": "<max id из CH_MIGRATIONS>",
  "generated_at": "…", "git_commit": "…",
  "sample_id": "…", "catalog_id": "…", "tickers": ["SBER", "…15 всего…"],
  "panel_start": "…", "panel_end": "…",
  "rows": {"candles_daily": 7500, "…": "…"},
  "sha256": {"candles_daily.native.gz": "…"},
  "clickhouse_version": "25.8.x"
}
```

Правила импорта:
1. `install.sh` сравнивает `manifest.ch_schema_version` с `CH_MIGRATIONS[-1][0]` текущего кода
   (`python -c "from tinvest.clickhouse.schema import CH_MIGRATIONS; print(CH_MIGRATIONS[-1][0])"`).
   Не совпало ⇒ **сид не импортируется** (предупреждение + `--reseed` для принудительного).
   Это защита от «дефолтного портфеля, посчитанного другой версией кода».
2. Идемпотентность: `SELECT count() FROM sample_publications` > 0 ⇒ пропустить.
3. `--reseed` = `DROP DATABASE IF EXISTS tinvest` + миграции из кода + импорт (требует `--force`).
4. Схему создаёт приложение, не shell: `python -c "from tinvest.clickhouse.client import get_client;
   from tinvest.clickhouse.migrate import ensure_schema; ensure_schema(get_client())"` — `get_client()`
   сам делает `CREATE DATABASE`. DDL в скриптах не дублируется.
5. Импорт: `gzip -dc f.native.gz | clickhouse client --query "INSERT INTO tinvest.<t> FORMAT Native"`.
6. Верификация: row counts из манифеста, `sample_id`, диапазон дат; sha256 до импорта.

Ограничение (честно в README): **live-прогон офлайн невозможен** — `MarketService._collect_universe`
всегда ходит в `Client(token).instruments.shares()` (`tinvest/market/service.py:187-196`). Seed даёт
данные, `/api/tickers`, SQL и аналитику; для live нужен токен, демо работает без всего.

---

## 6. Точка входа: `tinvest`

Один бинарь `$PREFIX/bin/tinvest` (`#!/usr/bin/env bash`, только coreutils/procps), симлинк в
`~/.local/bin`. Каталоги берёт из `$PREFIX/share/paths.conf`, переменные — из `$ETC/config.env`.

| Команда | Поведение |
|---|---|
| `tinvest` / `tinvest --demo` | `tinvest`: поднять сервисы → миграции CH → `exec python -m tinvest.tui.cli`; `--demo`: сервисы **не** поднимаются (demo не требует ни CH, ни PG, ни токена) |
| `tinvest api` | то же, затем `exec python -m tinvest.api` (foreground, 127.0.0.1) |
| `tinvest stop` | `SYSTEM SHUTDOWN` в CH + `pg_ctl -m fast stop`; PG — только если включён |
| `tinvest status` | порты слушаются / `SELECT 1` в CH / `pg_isready` / pid, короткая таблица |
| `tinvest doctor` | чек-лист §11 |
| `tinvest logs [ch\|pg]` | `tail -n 200` соответствующего лога |
| `tinvest token set <TOKEN>` | атомарная замена `TINVEST_TOKEN` в `config.env` (tmp+`mv`), без вывода токена |
| `tinvest reseed [--force]` | §5, п.3 |
| `tinvest ch -- …` | vendor `clickhouse client` с нужными host/port/user/password |
| `tinvest psql` | vendor `psql` на unix-сокет `$DATA/run` |
| `tinvest version` | версия из `dist-info/manifest.json` |

Семантика запуска (важно для «без танцев»):
- сервисы **не** стартуют при загрузке ОС и **не** остаются после `install.sh` — только по требованию;
- готовность CH: poll `clickhouse client --query "SELECT 1"` до 60 с, при таймауте — `tail` лога и код 1;
- готовность PG: `pg_ctl -w start -t 60` (сам ждёт), затем `pg_isready`;
- переменные обёртки: `LD_LIBRARY_PATH=$PREFIX/vendor/lib`, `SSL_CERT_FILE=$ETC/ca-bundle.crt`,
  `REQUESTS_CA_BUNDLE`, `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` (grpc/T-Invest SDK), `MPLBACKEND=Agg`,
  `PYTHONDONTWRITEBYTECODE=1`, `PATH=$PREFIX/app/.venv/bin:$PREFIX/runtime/bin:$PATH`;
- `cd $PREFIX/app` перед `exec`;
- неизвестная подкоманда (и аргумент не `-…`) → короткая справка, код 2.

**Два процесса одновременно** (TUI + `tinvest api`): с PG всё ок; с `--no-postgres` (файловый стор)
оба видят очередь друг друга, но атомарного захвата нет — в README одна строка
«не запускайте TUI и API одновременно в файловом режиме».

---

## 7. Конфигурация

`$ETC/config.env` (0600, генерируется; при обновлении **сохраняется**):

```ini
TINVEST_TOKEN=
TINVEST_API_HOST=127.0.0.1
TINVEST_API_PORT=18000
TINVEST_RUN_STORE=postgres
TINVEST_DATABASE_URL=postgresql://tinvest:<hex>@127.0.0.1:15432/tinvest
TINVEST_RUNS_DIR=<DATA>/app-data/state/runs
TINVEST_CLICKHOUSE_HOST=127.0.0.1
TINVEST_CLICKHOUSE_PORT=18123
TINVEST_CLICKHOUSE_DB=tinvest
TINVEST_CLICKHOUSE_USER=tinvest
TINVEST_CLICKHOUSE_PASSWORD=<hex>
MPLBACKEND=Agg
```

- Формат — совместим и с python-dotenv, и с `sh` (`set -a; . config.env`). Без `export`, кавычек и пробелов; пароли — hex (`openssl rand -hex 24`).
- С `--no-postgres`: `TINVEST_RUN_STORE=file`, `TINVEST_DATABASE_URL=` (пусто).
- `TINVEST_OWNER_HOST` не задаём (см. §2.2).
- Порты по умолчанию **не** системные: `18000` (API), `18123` (CH HTTP), `19000` (CH native), `15432` (PG). Причина — на дев-машине заняты docker compose (`8000/8123/9000`).
- Секреты не попадают в `logs/install.log` (маскирование), в `users.xml` — только `password_sha256_hex` (hex в верхнем регистре).

ClickHouse `users.xml`: один пользователь `tinvest` с `password_sha256_hex`, `<networks><ip>127.0.0.1</ip></networks>`,
`<grants><query>GRANT ALL ON *.*</query></grants>`, `access_management=0`; **пользователь `default` удалён**
(иначе остаётся вход без пароля с localhost). `config.xml`: `path/tmp_path/user_files_path/format_schema_path`
в `$DATA`, `listen_host=127.0.0.1`, `http_port`, `tcp_port`, `users_config`, `<logger>` с ротацией
(обязателен для `--daemon`), `timezone=UTC`, `mark_cache_size=268435456`, `max_server_memory_usage_to_ram_ratio=0.5`,
interserver-секции нет.

PostgreSQL: `initdb -D $DATA/postgres/data -U tinvest --pwfile=… --auth-local=trust --auth-host=scram-sha-256
--locale=C --encoding=UTF8`; `listen_addresses='127.0.0.1'`, `port=15432`, `unix_socket_directories='$DATA/run'`,
`max_connections=50`, `shared_buffers=128MB`, `password_encryption=scram-sha-256`, `logging_collector=off`
(лог через `pg_ctl -l`); `pg_hba`: `local all all trust`, `host all all 127.0.0.1/32 scram-sha-256`.
После старта: `createdb -h $DATA/run -U tinvest tinvest`. Схему создаёт приложение.

CA: `$ETC/ca-bundle.crt` = системный bundle (`/etc/ssl/certs/ca-certificates.crt` или
`/etc/pki/tls/certs/ca-bundle.crt`, что найдётся) + оба российских корня. Системный trust store не трогаем.

---

## 8. `install.sh`

Флаги: `--prefix`, `--data-dir`, `--etc-dir`, `--bin-dir`, `--api-port`, `--pg-port`, `--ch-http-port`,
`--ch-tcp-port`, `--no-postgres`, `--no-seed`, `--reseed`, `--force`, `--force-secrets`, `--dry-run`,
`--online` (аварийный fallback: тянуть колёса из сети), `--drop-wheels`, `--non-interactive`.

Preflight:
- **не root** (`id -u != 0`) — PG всё равно откажется стартовать под root;
- `uname -m = x86_64`; glibc ≥ 2.28 (`getconf GNU_LIBC_VERSION` / `ldd --version`);
- в архиве есть `runtime/bin/python3.12`, `vendor/clickhouse`, `app/pyproject.toml`, `share/seed/manifest.json`;
- свободное место: ≥ 4 ГБ при первой установке, ≥ 6 ГБ при обновлении;
- каталоги: `$PREFIX` не `/`, не `$HOME`, не `$HOME/.local`, не `$SRC_DIR`; при существующем `$PREFIX`
  без маркера `.installed` — отказ без `--force`;
- порты свободны (кроме случая, когда это наши уже запущенные сервисы).

Алгоритм (идемпотентный, `trap` с откатом):

1. `cp -a $SRC_DIR/. $PREFIX.new/`, затем: остановить наши сервисы → `mv $PREFIX $PREFIX.old` (если был) → `mv $PREFIX.new $PREFIX`.
2. Создать `$DATA/{clickhouse/{data,tmp,logs,user_files,format_schemas},postgres,app-data/state/{runs,chats,portfolios},app-data/results,logs,run}` (0700), `$ETC` (0700), `$BIN` (0755).
3. Секреты: если `$ETC/config.env` есть — переиспользовать пароли/порты (при явно переданном флаге порта — предупредить и оставить старые), иначе сгенерировать.
4. Отрендерить `config.env`, `share/paths.conf`, CH `config.xml`/`users.xml`, PG `postgresql.conf`/`pg_hba.conf`, `ca-bundle.crt`.
5. Симлинки: `app/.env`, `app/data`, `app/tinvest/results` (перед `ln` — `rm -rf app/tinvest/results`).
6. Venv: fixup + проверка `import tinvest, sklearn, textual`; при провале — офлайн-bootstrap (§4).
7. PG (если включён): `initdb` (если `data/` пуст) → `pg_ctl start` → `createdb`.
8. CH: `vendor/clickhouse server --config-file=… --daemon` → wait `SELECT 1`.
9. Миграции CH (хелпер из §5.4) → проверка `ch_schema_version` → импорт seed + верификация (§5).
10. **Остановить сервисы** (после установки ничего не висит в `ps`), удалить `$PREFIX.old`, `--drop-wheels` → вычистить `vendor/wheels`.
11. Симлинк `$BIN/tinvest`; если `$BIN` нет в `$PATH` — напечатать одну строку, как добавить.
12. Резюме: пути, порты, `tinvest`, `tinvest api`, `tinvest doctor`, «токен не задан — demo работает без него».

Откат при ошибке после swap: остановить сервисы, `rm -rf $PREFIX`, `mv $PREFIX.old $PREFIX`, данные не трогать.
Лог: `$DATA/logs/install.log` (секреты маскируются).

## 9. `uninstall.sh`

`stop` → удалить `$PREFIX` и `$BIN/tinvest`. **Данные и `$ETC` сохраняются.** `--purge` (с
подтверждением или `--yes`) удаляет `$DATA` и `$ETC`. Никаких системных изменений нет, поэтому
uninstall тривиален — это часть аргумента за user-mode.

---

## 10. CI (`.github/workflows/release-linux.yml`)

Триггеры: `push: branches: [master]`, `workflow_dispatch` (`refresh_seed`, `publish`). Тег `v*` — только
источник номера версии для нумерованных релизов, не отдельный триггер. Develop не собираем.

Jobs:
1. `vendor` — ubuntu-22.04: скачать PBS/uv/CH (sha256), собрать PG (cache по `PG_VERSION`+флагам), wheelhouse (cache по хэшу `uv.lock`), libgomp; artifact `runtime-vendor`.
2. `seed` — при `refresh_seed && secrets.TINVEST_TOKEN`: CH service-container 25.8, `uv sync`, `python -m tinvest.research` (RUN_STORE=file), экспорт Native; иначе — `packaging/portable/seed` из репо.
3. `package` — дерево, `manifest.json`, `SHA256SUMS`, tar (см. ниже), artifact.
4. `smoke` — матрица **контейнеров без systemd** (теперь можно): `ubuntu:22.04`, `debian:11` (glibc 2.31), `debian:10` (glibc 2.28 — пол), `almalinux:8`. В каждом: создать непривилегированного пользователя, `unshare -n ./install.sh --non-interactive`, `tinvest doctor`, `/api/tickers` = 15 через `tinvest api` (или python-хелпер), повторный `install.sh` (идемпотентность), `./uninstall.sh --purge --yes`, `tinvest --help`.
5. `release` — при `push: master` (или `publish`): обновить rolling `latest`-pre-release, ассет `tinvest-linux-x86_64-<sha7>.tar.gz` + `.sha256` + `manifest.json`.

Обязательные smoke-проверки сверх матрицы:
- **релокация venv**: распаковать в `/tmp/a`, установить, распаковать в `/tmp/b`, установить и запустить — оба работают;
- **офлайн**: `unshare -n` на всём прогоне установки (кроме явного `--online`);
- **порты**: занятый `18123` → внятная ошибка с подсказкой флага;
- **файловый режим**: одна ячейка матрицы ставится с `--no-postgres` (TUI + история прогонов без PG);
- **секреты**: `grep -F` пароля из `config.env` по `logs/install.log` и по `dist-info/` не находит;
- tar: `--sort=name --mtime=@$SOURCE_DATE_EPOCH --owner=0 --group=0 --numeric-owner`.

Интерактивный TUI в CI не тестируем (нужен TTY): `tinvest --help`, `python -m tinvest.tui.cli --help`
и headless demo-прогон через `demo_run_experiment` — этого достаточно.

---

## 11. `tinvest doctor` (приёмка)

1. `$PREFIX/runtime/bin/python3.12 -V` = 3.12; venv импортирует `tinvest`, `sklearn`, `textual`.
2. PG (если включён): `pg_isready`, `SELECT 1`, наличие таблицы `runs` после первого обращения.
3. CH: `SELECT 1`; `count() FROM candles_daily FINAL` > 0; `sample_publications` содержит `sample_id` из манифеста; 15 тикеров в последнем каталоге.
4. `$DATA/app-data/state` записывается; `config.env` 0600 и принадлежит текущему пользователю; `app/.env` — рабочий симлинк.
5. Порты слушаются только на `127.0.0.1`.
6. Версия из `dist-info/manifest.json` совпадает с `pyproject.toml` (дрейф — предупреждение).
7. `tinvest stop` → процессы завершились; повторный `tinvest` → снова работает.

---

## 12. Риски

| Риск | Mitigation |
|---|---|
| glibc < 2.28 | preflight с понятным текстом; smoke на `debian:10` |
| venv из архива не переехал | fixup + проверка импортом + офлайн-bootstrap (§4) |
| `t-tech-investments` нет в wheelhouse | CI-шаг: офлайн-install в чистом контейнере на этапе `package` |
| libgomp нет в системе | vendor + `LD_LIBRARY_PATH`; `doctor` проверяет `import sklearn` |
| CH не стартует | лог в `$DATA/logs`, `--daemon` требует `<logger>` (есть); `timeout` 60 с с `tail` лога |
| порт занят (дев-стек) | несистемные порты + preflight + флаги |
| seed от другой версии схемы | `ch_schema_version` в манифесте, отказ от импорта (§5) |
| лицензия SDK | юр. проверка до публикации |
| два процесса в файловом режиме | одна строка в README |
| апгрейд | сохраняем `$ETC`/`$DATA`, меняем `$PREFIX`, миграции идемпотентны |
| размер | архив ~0.6–0.8 ГБ (CH ~300–500 МБ gz + Python ~40 + колёса ~150–250), установлено ~2 ГБ |

---

## 13. Что НЕ делаем (осознанно)

- Никакого root, systemd, `/opt`, `/etc`, `/var`, `/usr/local/bin`, `tmpfiles.d`, системного пользователя.
- Никакого kiosk-юнита `tinvest-tui@` и вообще юнитов для TUI.
- Никакого `backup`/`restore`, `pg_dump -Fc`.
- Не меняем код приложения: ни `project_root()`, ни `results_root()`.
- Не тащим legacy parquet (`data/processed`, 26 МБ) — есть AST-guard тест.
- Не включаем runs/чаты/`tui.json` в архив (персональная история; сид — только рыночные данные).
- Не ставим Docker; не публикуем порты наружу по умолчанию.
- Не делаем AppImage/Flatpak/Snap/PyInstaller.
- Не собираем дистрибутив на push в develop.

---

## 14. План для реализующего агента

| Фаза | Содержание | DoD |
|---|---|---|
| 0 | Зафиксировать дефолты §1 (особенно: PG default, порты, `ch_schema_version` в seed, лицензия SDK) | вопросы закрыты |
| 1 | `lib/common.sh`, шаблоны, `install.sh`/`uninstall.sh` с `--dry-run` | dry-run рендерит все конфиги; `bash -n`/`shellcheck` чисто |
| 2 | `vendor`-джоба CI: PBS/uv/CH/PG/libgomp/wheels, пины + sha256, кеши | artifact `runtime-vendor` зелёный |
| 3 | Готовый `.venv` в архиве + fixup + проверка + bootstrap-fallback | установка из архива проходит в `debian:10` без сети |
| 4 | `make_seed.py` + закоммиченный seed + манифест + импорт/верификация | сид импортируется в пустой CH, counts сходятся, повтор — skip |
| 5 | Лаунчер `tinvest` целиком (start/stop/status/doctor/token/reseed/logs/api/ch/psql) | «распаковал → `./install.sh` → `tinvest`» на чистой Ubuntu-VM |
| 6 | `package`+`smoke`+`release` (master), матрица, sha256, README_INSTALL | push в master публикует рабочий rolling-релиз |
| 7 | README_INSTALL, troubleshooting, shellcheck/bats | документация покрывает §11 |

Ссылки-якоря для проверки фактов (всё проверено по коду):

- `tinvest/common/paths.py` — `project_root()`, `results_root()`;
- `tinvest/runs/store_factory.py` — `auto` → `file` без DSN, `postgres` при наличии;
- `tinvest/runs/store.py` — `FileRunStore`, атомарная запись, пересканирование каталога;
- `tinvest/api/app.py` — `/api/health`, `/api/tickers` (503 при недоступном CH);
- `tinvest/clickhouse/client.py` — `get_client()` сам делает `CREATE DATABASE`;
- `tinvest/clickhouse/migrate.py` — `ensure_schema(client)` идемпотентен;
- `tinvest/market/ingest.py:44` — `MARKET_HISTORY_DAYS = 730`;
- `tests/test_store_contract.py` — общий контракт для файлового и PG-стора;
- `tests/test_no_legacy_file_market_path.py` — AST-guard против legacy parquet.
