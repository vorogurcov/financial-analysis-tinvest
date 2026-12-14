# tinvest — портативная установка для Linux x86_64

Архив ставится целиком в домашний каталог пользователя: **без root, без
systemd, без сети и без системных пакетов**. Внутри уже лежат Python 3.12,
готовое окружение приложения, ClickHouse, PostgreSQL и все Python-колёса.

```bash
tar xzf tinvest-linux-x86_64-*.tar.gz
cd tinvest-linux-x86_64
./install.sh          # без sudo, офлайн, ~2–4 минуты
tinvest               # TUI
```

Если `~/.local/bin` не в `PATH`, `install.sh` напечатает одну строку, как его
добавить. Полный путь к лаунчеру — `~/.local/bin/tinvest`.

## Требования

| Что | Значение |
|---|---|
| Архитектура | x86_64 |
| glibc | ≥ 2.28 (Debian 10+, Ubuntu 20.04+, RHEL/AlmaLinux 8+) |
| Оболочка и утилиты | bash, coreutils (tar, gzip, sha256sum, sed, df, head) |
| Права | обычный пользователь; root запрещён (PostgreSQL не стартует под root) |
| Место на диске | ≥ 4 ГБ при первой установке, ≥ 6 ГБ при обновлении |
| Сеть | не нужна; наоборот, установка проверяется с выключенной сетью |

Docker, Node.js, компиляторы и системный PostgreSQL не нужны.

## Что и куда ставится

```text
~/.local/opt/tinvest/          код, runtime, vendor (заменяется при обновлении)
  app/.venv/                   готовое окружение Python
  app/.env -> ~/.config/tinvest/config.env
  app/data -> ~/.local/share/tinvest/app-data
  app/tinvest/results -> ~/.local/share/tinvest/app-data/results
  share/paths.conf             раскладка каталогов для лаунчера
~/.config/tinvest/             конфигурация и секреты (0700/0600)
  config.env                   токен, DSN, пароли БД
  clickhouse/{config,users}.xml
  postgres/{postgresql.conf,pg_hba.conf}
  ca-bundle.crt                системные корни + российские корни T-Bank
~/.local/share/tinvest/        данные (0700)
  clickhouse/                  данные ClickHouse
  postgres/data/               кластер PostgreSQL
  app-data/state/              прогоны, чаты, портфели, tui.json
  app-data/results/            результаты прогонов
  logs/                        install.log, postgres.log, clickhouse*.log
  run/                         unix-сокет PostgreSQL, pid-файл ClickHouse
~/.local/bin/tinvest           симлинк на ~/.local/opt/tinvest/bin/tinvest
```

Любой каталог переопределяется флагом `--prefix`, `--data-dir`, `--etc-dir`,
`--bin-dir`. Пути в `paths.conf` и `config.env` ограничены безопасным набором
символов (буквы, цифры, `. _ / + @ % : = , -`), поэтому каталоги с пробелами
или `$` не поддерживаются осознанно.

## Команды

| Команда | Что делает |
|---|---|
| `tinvest` | поднимает PostgreSQL (если включён) и ClickHouse, применяет миграции ClickHouse, открывает TUI |
| `tinvest --demo` | TUI на синтетических данных; сервисы, токен и сеть не нужны |
| `tinvest api` | то же, затем HTTP API в форграунде на `127.0.0.1:18000` |
| `tinvest stop` | останавливает ClickHouse и PostgreSQL |
| `tinvest status` | что запущено, где и на каких портах |
| `tinvest doctor` | чек-лист установки; `--lifecycle` дополнительно проверяет stop/start |
| `tinvest logs [ch\|pg]` | последние 200 строк лога; без аргумента — `install.log` |
| `tinvest token set <TOKEN>` | атомарно меняет `TINVEST_TOKEN`, токен не печатается |
| `tinvest reseed --force` | удаляет базу ClickHouse и импортирует seed заново |
| `tinvest ch -- …` | клиент ClickHouse с правильными host/port/user/password |
| `tinvest psql` | `psql` на локальный unix-сокет |
| `tinvest version` | версия из `dist-info/manifest.json` |

Сервисы **не** автозапускаются при загрузке ОС и **не** остаются висеть после
`install.sh`: они стартуют по требованию и останавливаются `tinvest stop`.

### Порты

По умолчанию используются несистемные порты, чтобы не пересекаться с
docker compose на машине разработчика:

| Сервис | Порт |
|---|---|
| HTTP API | 18000 |
| PostgreSQL | 15432 |
| ClickHouse HTTP | 18123 |
| ClickHouse native | 19000 |

Все слушатели привязаны к `127.0.0.1`. Переопределение:
`./install.sh --api-port 18001 --pg-port 15433 --ch-http-port 18124 --ch-tcp-port 19001`.
Флаги портов действуют только при первой установке: при обновлении
существующие порты сохраняются, о расхождении печатается предупреждение.

## Токен и конфигурация

`config.env` (0600) — единственный источник правды. Формат совместим и с
python-dotenv, и с `sh`:

```bash
tinvest token set t.xxxxxxxxxxxxxxxx
```

Токен нужен только для live-прогонов через T-Invest API. Демо, `/api/tickers`,
SQL и аналитика по seed работают без токена.

## Данные по умолчанию (seed)

В архив закоммичен снимок портфеля `default` (15 тикеров: SBER, LKOH, GAZP,
VTBR, T, YDEX, X5, ROSN, NVTK, GMKN, PLZL, TATN, MOEX, CHMF, MTSS) — свечи,
каталог бумаг, панель, журналы и таблица миграций. Импорт делает `install.sh`:

1. `ch_schema_version` из `share/seed/manifest.json` должен совпасть с
   последней миграцией кода; иначе seed пропускается с предупреждением.
2. Повторный запуск ничего не импортирует: маркер — непустая
   `sample_publications`.
3. `tinvest reseed --force` удаляет базу ClickHouse, накатывает миграции заново
   и импортирует seed; нужен только если данные испорчены.

Проверка целостности — sha256 каждого файла до импорта, затем сверка количества
строк, `sample_id`, диапазона дат и набора тикеров.

**Ограничение:** live-прогон в офлайне невозможен — `MarketService` всегда
ходит в T-Invest API за каталогом бумаг. Seed даёт офлайн TUI, `/api/tickers`,
SQL и аналитику; для live-прогонов нужен токен и сеть.

## Режим без PostgreSQL

На машинах, где `initdb`/демон неудобны:

```bash
./install.sh --no-postgres
```

История прогонов тогда хранится в файлах, а PostgreSQL не запускается вообще.
Ограничение: **не запускайте TUI и `tinvest api` одновременно** в файловом
режиме — атомарного захвата очереди у файлового стора нет.

## Обновление

```bash
tar xzf tinvest-linux-x86_64-<новый>.tar.gz
cd tinvest-linux-x86_64
./install.sh
```

Заменяется только `~/.local/opt/tinvest`; `~/.config/tinvest` и
`~/.local/share/tinvest` остаются, пароли и токен переиспользуются, миграции
идемпотентны. `--force-secrets` перегенерирует пароли БД (токен сохраняется).

## Проверка после установки

```bash
tinvest doctor
```

Проверяются: Python 3.12 и импорт `tinvest`/`sklearn`/`textual`, PostgreSQL
(`pg_isready`, `SELECT 1`, таблица `runs`), ClickHouse (`SELECT 1`, свечи,
`sample_id` и 15 тикеров из seed), запись в state-каталог, права `config.env`,
рабочий симлинк `app/.env`, прослушивание только `127.0.0.1` и версия из
`dist-info`.

`tinvest doctor --lifecycle` дополнительно делает `stop` → проверка, что
процессов нет → `start` → проверка.

## Удаление

```bash
./uninstall.sh              # код и лаунчер; данные и конфиг остаются
./uninstall.sh --purge --yes  # удалить также данные и секреты
```

Системных изменений нет, поэтому удаление сводится к удалению двух каталогов.

## Troubleshooting

**«glibc … is too old».** Нужна glibc ≥ 2.28. На Debian 9 / Ubuntu 18.04
дистрибутив не заработает — обновите систему или используйте Docker.

**«port … is already in use».** Порт занят; в сообщении есть флаг для смены.
Проверьте `tinvest status` и остановите чужой процесс или переустановите с
`--ch-http-port`/`--pg-port`/`--api-port`.

**`tinvest` не находится.** Добавьте `~/.local/bin` в `PATH`:

```bash
export PATH="$HOME/.local/bin:$PATH"   # в ~/.profile или ~/.bashrc
```

**ClickHouse не стартует.** `tinvest logs ch`; конфиг —
`~/.config/tinvest/clickhouse/config.xml`, каталог данных —
`~/.local/share/tinvest/clickhouse/`.

**PostgreSQL не стартует.** `tinvest logs pg`; лог пишется `pg_ctl -l`, конфиг —
`~/.config/tinvest/postgres/postgresql.conf`.

**«Seed was built for schema …, code is at …».** Seed от другой версии кода и
намеренно не импортируется. Пересоберите seed (`packaging/portable/make_seed.py`)
или установите с `--no-seed`.

**«The bundled virtualenv did not survive relocation».** `install.sh`
автоматически пересобирает окружение из `vendor/wheels` (офлайн). Если в архиве
нет `vendor/wheels`, нужен `--online` — это аварийный путь с сетью.

**Обновление поверх сломанной установки.** `./install.sh --force` заменит
`$PREFIX`, не трогая данные.

**Где логи.** `~/.local/share/tinvest/logs/install.log`,
`clickhouse.log`, `clickhouse.err.log`, `postgres.log`. Секреты в
`install.log` не пишутся.

## Безопасность и лицензии

* Пароли БД генерируются при установке (hex из `/dev/urandom`), лежат в
  `config.env` (0600). В `users.xml` ClickHouse только `password_sha256_hex`.
* Пользователь ClickHouse `default` удалён — входа без пароля с localhost нет.
* Все сервисы слушают только `127.0.0.1`; наружу порты не публикуются.
* Лицензии Python-колёс собраны в `vendor/LICENSES/` (генерируются из
  `*.dist-info`, не вручную). Лицензию `t-tech-investments` на
  редистрибуцию нужно проверить перед публичным релизом.
