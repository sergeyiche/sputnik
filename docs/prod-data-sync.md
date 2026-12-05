# Синхронизация данных с прода на локалку

Скрипт: [`scripts/pull-prod-data.sh`](../scripts/pull-prod-data.sh)

Нужен, чтобы разбирать ответы ассистента на копии прод-данных, не трогая прод:
сессии, навыки, промпты и база знаний на локалке должны быть такими же, как на
`spootnik.online`.

## Что синхронизируется

| Что | Откуда | Куда |
|---|---|---|
| `platform.db` | `/opt/oracool/data/platform/platform.db` | `data/platform/platform.db` |
| Организации | `/opt/oracool/data/tenants/` | `data/tenants/` |
| Глобальные промпты | `/opt/oracool/data/prompts/` | `data/prompts/` |

`platform.db` снимается через `VACUUM INTO` во временный файл на проде — это
согласованный снимок, а не копирование «на живую». На проде ничего не пишется
в `/opt/oracool`; временный файл удаляется после скачивания.

## Что не синхронизируется

- Код, `.env`, сертификаты, `config/`, лендинг — они остаются локальными.
- Chroma не копируется с прода (это живой индекс, копия «на живую» может быть
  несогласованной). После загрузки документов скрипт **пересобирает** коллекцию
  тенанта локально из полученных знаний.

## Безопасность

- Перед изменениями скрипт делает резервную копию в `data/backups/prod-sync-<UTC>/`.
  По умолчанию хранятся последние 5 копий (`KEEP_BACKUPS`).
- Локальный API останавливается на время замены `platform.db`, затем запускается
  снова. Это нужно, чтобы SQLite не держал старый файл.
- Если API не поднялся, скрипт завершится с ошибкой; бэкап останется на месте.

## Использование

```bash
# Обычный запуск: снимок + пересборка Chroma для parkinson
./scripts/pull-prod-data.sh

# Посмотреть, что изменится, ничего не трогая
./scripts/pull-prod-data.sh --dry-run

# Только данные, без пересборки Chroma
./scripts/pull-prod-data.sh --no-reindex

# Несколько тенантов
TENANT_SLUGS=parkinson,help ./scripts/pull-prod-data.sh

# Другой прод-хост/каталог
PROD_HOST=root@spootnik.online PROD_ROOT=/opt/oracool ./scripts/pull-prod-data.sh

# После синхронизации проверить конкретную сессию
VERIFY_SESSION=e9b3faba-7841-4abd-bbb8-49fc1020e6ed ./scripts/pull-prod-data.sh
```

Полезные переменные:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `PROD_HOST` | `root@spootnik.online` | SSH-хост прода |
| `PROD_ROOT` | `/opt/oracool` | Каталог прода |
| `TENANT_SLUGS` | `parkinson` | Какие тенанты пересобирать |
| `WITH_REINDEX` | `1` | Пересобирать ли Chroma |
| `RESTART_API` | `1` | Останавливать/запускать локальный API |
| `BACKUP` | `1` | Делать ли резервную копию |
| `KEEP_BACKUPS` | `5` | Сколько копий хранить |
| `API_PORT` | `8000` | Порт локального API |
| `VERIFY_SESSION` | пусто | id сессии, которую проверить после синхронизации |

## Проверка после запуска

Локальная админка тенанта: `http://parkinson.spootnik.local:8080/admin/`
(API — `http://parkinson.spootnik.local:8000`). Имена уже должны быть в `/etc/hosts`.

```bash
# API
curl -s http://127.0.0.1:8000/health

# База знаний тенанта parkinson
curl -s -H 'Host: parkinson.spootnik.local' \
  http://127.0.0.1:8000/v1/knowledge/status | python3 -m json.tool

# Целевая сессия
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("data/platform/platform.db")
row = c.execute(
    "select id, topic, updated_at from chat_sessions where id = ?",
    ("e9b3faba-7841-4abd-bbb8-49fc1020e6ed",),
).fetchone()
print(row)
PY
```

Ожидаемо: `sessions` больше, чем было локально; целевая сессия находится;
`chunk_count` и `document_count` соответствуют прод-базе знаний.

## Восстановление локального состояния

Если нужно откатиться:

```bash
BACKUP=data/backups/prod-sync-<UTC>
cp -a "$BACKUP/platform.db" data/platform/platform.db
rsync -a "$BACKUP/tenants/" data/tenants/
rsync -a "$BACKUP/prompts/" data/prompts/
docker compose restart api
```

Первый бэкап после внедрения скрипта — это исходное локальное состояние; его
лучше сохранить отдельно, если локальная база ещё нужна. В этом репозитории он
переименован в `data/backups/local-original-<UTC>` — ротация `prod-sync-*` его
не трогает.

## Ограничения

- Локальный код может отличаться от прод-кода. Пересборка Chroma идёт локальным
  кодом, поэтому нарезка чанков может отличаться от прод-индекса. Для проверки
  логики ответов это нормально; для байт-в-байт копии индекса нужен отдельный
  согласованный снимок Chroma.
- Прод-индекс может содержать устаревшие документы, которых уже нет в папке
  `knowledge` (например, «О фонде.txt»). Локальная пересборка их удаляет, поэтому
  `document_count`/`chunk_count` могут быть меньше прод-значений — это ожидаемо.
- При старте API локальный `PlatformStore` может применить миграции и добавить
  недостающие навыки из текущего кода. То есть после запуска локальная БД — это
  «прод-данные + локальные миграции», а не абсолютно точная копия.
- `data/tenants/` — зеркало прода: локальные правки в этих файлах будут затёрты
  при следующем запуске. Для экспериментов с промптом используйте админку или
  отдельную версию промпта, а не правку файла в `data/tenants/`.
