#!/usr/bin/env bash
# Снять согласованный снимок данных прод-стенда и раскатать его локально.
#
# Что синхронизируется:
#   * data/platform/platform.db  — согласованный снимок (VACUUM INTO), не копия «на живую»
#   * data/tenants/             — знания, промпты, брендинг всех организаций
#   * data/prompts/             — глобальные версии промпта (legacy)
#
# Что НЕ синхронизируется: код, .env, сертификаты, config/, landing.
# Chroma не копируется с прода (это живой 230-МБ индекс); после загрузки данных
# скрипт пересобирает коллекцию тенанта локально из полученных документов.
#
# Продукт read-only: на проде выполняются только SELECT-подобные операции
# (VACUUM INTO во временный файл) и чтение rsync. Ничего не пишется в /opt/oracool.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PROD_HOST="${PROD_HOST:-root@spootnik.online}"
PROD_ROOT="${PROD_ROOT:-/opt/oracool}"
PROD_DB="${PROD_DB:-$PROD_ROOT/data/platform/platform.db}"
PROD_TENANTS="${PROD_TENANTS:-$PROD_ROOT/data/tenants}"
PROD_PROMPTS="${PROD_PROMPTS:-$PROD_ROOT/data/prompts}"

LOCAL_DB="${LOCAL_DB:-$ROOT/data/platform/platform.db}"
LOCAL_TENANTS="${LOCAL_TENANTS:-$ROOT/data/tenants}"
LOCAL_PROMPTS="${LOCAL_PROMPTS:-$ROOT/data/prompts}"

# parkinson — тенант, который пересобираем по умолчанию. Несколько — через запятую.
TENANT_SLUGS="${TENANT_SLUGS:-parkinson}"
WITH_REINDEX="${WITH_REINDEX:-1}"
RESTART_API="${RESTART_API:-1}"
BACKUP="${BACKUP:-1}"
BACKUP_ROOT="${BACKUP_ROOT:-$ROOT/data/backups}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"
API_PORT="${API_PORT:-8000}"
VERIFY_SESSION="${VERIFY_SESSION:-}"

DRY_RUN=0
REMOTE_TMP=""
LOCAL_TMP=""
BACKUP_DIR=""
API_STOPPED=0
API_STARTED=0

usage() {
    cat <<'EOF'
Usage: ./scripts/pull-prod-data.sh [options]

Options:
  --dry-run        показать, что будет синхронизировано, ничего не менять
  --no-reindex     не пересобирать Chroma после загрузки
  --no-restart     не останавливать/запускать локальный API
  --no-backup      не делать резервную копию локальных data/
  -h, --help       эта справка

Env:
  PROD_HOST        SSH-хост прода (по умолчанию root@spootnik.online)
  PROD_ROOT        каталог прода (по умолчанию /opt/oracool)
  TENANT_SLUGS     какие тенанты пересобирать, через запятую (по умолчанию parkinson)
  WITH_REINDEX=0   то же, что --no-reindex
  RESTART_API=0    то же, что --no-restart
  BACKUP=0         то же, что --no-backup
  BACKUP_ROOT      куда складывать резервные копии (по умолчанию data/backups)
  KEEP_BACKUPS     сколько последних копий хранить (по умолчанию 5; 0 — не чистить)
  VERIFY_SESSION   id сессии для проверки после синхронизации (необязательно)

Примеры:
  ./scripts/pull-prod-data.sh
  ./scripts/pull-prod-data.sh --dry-run
  WITH_REINDEX=0 ./scripts/pull-prod-data.sh
  TENANT_SLUGS=parkinson,help ./scripts/pull-prod-data.sh
EOF
}

log() { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

need() {
    command -v "$1" >/dev/null 2>&1 || die "Не найдена команда: $1"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --no-reindex) WITH_REINDEX=0; shift ;;
        --no-restart) RESTART_API=0; shift ;;
        --no-backup) BACKUP=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Неизвестный аргумент: $1 (см. --help)" ;;
    esac
done

cleanup() {
    if [[ -n "$REMOTE_TMP" ]]; then
        ssh "$PROD_HOST" "rm -rf '$REMOTE_TMP'" >/dev/null 2>&1 || true
    fi
    if [[ -n "$LOCAL_TMP" && -d "$LOCAL_TMP" ]]; then
        rm -rf "$LOCAL_TMP"
    fi
    if [[ "$API_STOPPED" == "1" && "$API_STARTED" == "0" && "$RESTART_API" == "1" ]]; then
        docker compose up -d api >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

need ssh
need rsync
need python3
if [[ "$WITH_REINDEX" == "1" || "$RESTART_API" == "1" ]]; then
    need docker
    need curl
fi

if [[ "$RESTART_API" != "1" ]]; then
    if [[ "$WITH_REINDEX" == "1" ]]; then
        die "--no-restart нельзя сочетать с переиндексацией: для docker exec нужен запущенный API"
    fi
    if command -v docker >/dev/null 2>&1 && [[ -n "$(docker compose ps -q api 2>/dev/null || true)" ]]; then
        die "--no-restart, но локальный API запущен. Остановите его вручную (docker compose stop api) и повторите"
    fi
fi

log "Проверяю прод: $PROD_HOST"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$PROD_HOST" "test -f '$PROD_DB'" \
    || die "На проде нет файла БД: $PROD_DB"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$PROD_HOST" "test -d '$PROD_TENANTS'" \
    || die "На проде нет каталога tenants: $PROD_TENANTS"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$PROD_HOST" "command -v python3 >/dev/null" \
    || die "На проде нет python3 (нужен для VACUUM INTO)"

if [[ "$DRY_RUN" == "1" ]]; then
    log "DRY RUN: локальные данные не меняются"
    printf 'БД:      %s -> %s\n' "$PROD_DB" "$LOCAL_DB"
    printf 'Tenants: %s/ -> %s/\n' "$PROD_TENANTS" "$LOCAL_TENANTS"
    printf 'Prompts: %s/ -> %s/\n' "$PROD_PROMPTS" "$LOCAL_PROMPTS"
    printf '\nrsync tenants:\n'
    rsync -n -rlptD --delete --itemize-changes "$PROD_HOST:$PROD_TENANTS/" "$LOCAL_TENANTS/" | head -40 || true
    printf '\nПересборка Chroma: %s\n' "$([[ "$WITH_REINDEX" == "1" ]] && echo да || echo нет)"
    exit 0
fi

if [[ "$BACKUP" == "1" ]]; then
    BACKUP_DIR="$BACKUP_ROOT/prod-sync-$(date -u +%Y%m%dT%H%M%SZ)"
    log "Резервная копия локальных данных: $BACKUP_DIR"
    mkdir -p "$BACKUP_DIR"
    if [[ -f "$LOCAL_DB" ]]; then
        cp -a "$LOCAL_DB" "$BACKUP_DIR/platform.db"
    fi
    if [[ -d "$LOCAL_TENANTS" ]]; then
        mkdir -p "$BACKUP_DIR/tenants"
        rsync -a "$LOCAL_TENANTS/" "$BACKUP_DIR/tenants/"
    fi
    if [[ -d "$LOCAL_PROMPTS" ]]; then
        mkdir -p "$BACKUP_DIR/prompts"
        rsync -a "$LOCAL_PROMPTS/" "$BACKUP_DIR/prompts/"
    fi
    printf '%s\n' \
        "Снимок локальных данных перед pull-prod-data.sh" \
        "Дата: $(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        "Восстановление: скопируйте platform.db, tenants/ и prompts/ обратно в data/." \
        > "$BACKUP_DIR/README.txt"

    if [[ "$KEEP_BACKUPS" =~ ^[0-9]+$ ]] && (( KEEP_BACKUPS > 0 )); then
        mapfile -t old_backups < <(
            ls -1dt "$BACKUP_ROOT"/prod-sync-* 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1))
        )
        for old_backup in "${old_backups[@]:-}"; do
            [[ -n "$old_backup" ]] || continue
            rm -rf "$old_backup"
        done
    fi
fi

if [[ -d "$LOCAL_TENANTS" && ! -w "$LOCAL_TENANTS" ]]; then
    die "Нет прав на запись в $LOCAL_TENANTS. Исправьте владельца (например, через docker run --rm --entrypoint chown ...) и повторите"
fi

if [[ "$RESTART_API" == "1" ]]; then
    log "Останавливаю локальный API, чтобы не держал старую SQLite"
    if docker compose stop api >/dev/null 2>&1; then
        API_STOPPED=1
    fi
fi

log "Делаю согласованный снимок platform.db на проде"
REMOTE_TMP="$(ssh "$PROD_HOST" 'mktemp -d /tmp/oracool-sync.XXXXXX')"
[[ -n "$REMOTE_TMP" ]] || die "Не удалось создать временный каталог на проде"

ssh "$PROD_HOST" python3 - "$PROD_DB" "$REMOTE_TMP/platform.db" <<'PY'
import sqlite3
import sys

src, dst = sys.argv[1], sys.argv[2]
con = sqlite3.connect(src)
try:
    con.execute("PRAGMA busy_timeout = 30000")
    # VACUUM INTO делает целостный снимок даже при активных читателях/писателях.
    con.execute("VACUUM INTO ?", (dst,))
finally:
    con.close()
PY

LOCAL_TMP="$(mktemp -d "${TMPDIR:-/tmp}/oracool-sync.XXXXXX")"
log "Забираю снимок БД"
rsync -a --progress "$PROD_HOST:$REMOTE_TMP/platform.db" "$LOCAL_TMP/platform.db"

log "Проверяю целостность снимка"
python3 - "$LOCAL_TMP/platform.db" <<'PY'
import sqlite3
import sys

path = sys.argv[1]
con = sqlite3.connect(path)
try:
    status = con.execute("PRAGMA integrity_check").fetchone()[0]
    if status != "ok":
        raise SystemExit(f"SQLite integrity_check: {status}")
    tenants = con.execute("SELECT count(*) FROM tenants").fetchone()[0]
    sessions = con.execute("SELECT count(*) FROM chat_sessions").fetchone()[0]
    print(f"ok: tenants={tenants}, sessions={sessions}")
finally:
    con.close()
PY

log "Раскатываю platform.db локально"
mkdir -p "$(dirname "$LOCAL_DB")"
# Старые WAL/SHM от прошлой базы не должны применяться к новому снимку.
rm -f "${LOCAL_DB}-wal" "${LOCAL_DB}-shm"
install -m 0644 "$LOCAL_TMP/platform.db" "$LOCAL_DB"

log "Синхронизирую tenants (знания, промпты, брендинг)"
mkdir -p "$LOCAL_TENANTS"
rsync -rlptD --delete --human-readable --stats \
    "$PROD_HOST:$PROD_TENANTS/" "$LOCAL_TENANTS/"

if ssh -o BatchMode=yes "$PROD_HOST" "test -d '$PROD_PROMPTS'"; then
    if [[ -d "$LOCAL_PROMPTS" && ! -w "$LOCAL_PROMPTS" ]]; then
        warn "Нет прав на $LOCAL_PROMPTS — пропускаю global prompts. Промпты организаций уже в data/tenants."
    else
        log "Синхронизирую global prompts"
        mkdir -p "$LOCAL_PROMPTS"
        rsync -rlptD --delete --human-readable --stats \
            "$PROD_HOST:$PROD_PROMPTS/" "$LOCAL_PROMPTS/"
    fi
fi

if [[ "$RESTART_API" == "1" ]]; then
    log "Запускаю локальный API"
    docker compose up -d api >/dev/null
    API_STARTED=1
    for _ in $(seq 1 90); do
        if curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1; then
            break
        fi
        sleep 2
    done
    curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null \
        || die "API не поднялся: http://127.0.0.1:${API_PORT}/health"
fi

if [[ "$WITH_REINDEX" == "1" ]]; then
    log "Пересобираю Chroma локально для: $TENANT_SLUGS"
    IFS=',' read -r -a slugs <<< "$TENANT_SLUGS"
    for slug in "${slugs[@]}"; do
        slug="$(printf '%s' "$slug" | tr -d '[:space:]')"
        [[ -n "$slug" ]] || continue
        printf '\n--- tenant: %s ---\n' "$slug"
        docker exec -i oracool-api python - "$slug" <<'PY'
import sys
from pathlib import Path

from apps.api.app.deps import get_ingest_runner
from packages.platform.context import tenant_var
from packages.platform.store import PlatformStore

slug = sys.argv[1]
store = PlatformStore(Path("/app/data/platform/platform.db"))
tenant = store.get_by_slug(slug)
if tenant is None:
    raise SystemExit(f"Тенант не найден: {slug!r}")
tenant_var.set(tenant)

runner = get_ingest_runner()
state = runner.start()
print(f"ingest: started ({state.status})")
runner.wait(timeout=3600)
state = runner.state
print(
    "ingest: "
    f"{state.status}; документов={state.documents}; "
    f"чанков={state.chunks_done}/{state.chunks_total}; "
    f"ошибка={state.error or '-'}"
)
if state.status != "succeeded":
    raise SystemExit(1)
PY
    done

    if [[ "$RESTART_API" == "1" ]]; then
        log "Перезапускаю API, чтобы сбросить кэш коллекции"
        docker compose restart api >/dev/null
        for _ in $(seq 1 90); do
            if curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null 2>&1; then
                break
            fi
            sleep 2
        done
        curl -fsS "http://127.0.0.1:${API_PORT}/health" >/dev/null \
            || die "API не поднялся после переиндексации"
    fi
fi

log "Проверяю локальную БД"
python3 - "$LOCAL_DB" <<'PY'
import sqlite3
import sys

con = sqlite3.connect(sys.argv[1])
try:
    tenants = con.execute("SELECT slug, name FROM tenants ORDER BY id").fetchall()
    sessions = con.execute("SELECT count(*) FROM chat_sessions").fetchone()[0]
    messages = con.execute("SELECT count(*) FROM chat_messages").fetchone()[0]
    skills = con.execute("SELECT count(*) FROM skills").fetchone()[0]
    print("tenants:", ", ".join(f"{slug} ({name})" for slug, name in tenants))
    print(f"sessions={sessions}, messages={messages}, skills={skills}")
finally:
    con.close()
PY

if curl -fsS -H 'Host: parkinson.spootnik.local' \
    "http://127.0.0.1:${API_PORT}/v1/knowledge/status" >/tmp/oracool-knowledge-status.json 2>/dev/null; then
    printf 'knowledge: '
    python3 - <<'PY'
import json

with open("/tmp/oracool-knowledge-status.json", encoding="utf-8") as handle:
    data = json.load(handle)
print(
    "collection=%s, chunks=%s, documents=%s"
    % (data.get("collection"), data.get("chunk_count"), data.get("document_count"))
)
PY
    rm -f /tmp/oracool-knowledge-status.json
fi

log "Готово"
cat <<EOF
Локальная БД: $LOCAL_DB
Локальные tenants: $LOCAL_TENANTS
Резервная копия: ${BACKUP_DIR:-не делалась}

Проверка API с тенантом parkinson:
  curl -H 'Host: parkinson.spootnik.local' http://127.0.0.1:${API_PORT}/v1/knowledge/status
EOF

if [[ -n "$VERIFY_SESSION" ]]; then
    printf '\nСессия %s: ' "$VERIFY_SESSION"
    python3 - "$LOCAL_DB" "$VERIFY_SESSION" <<'PY'
import sqlite3
import sys

path, session_id = sys.argv[1], sys.argv[2]
con = sqlite3.connect(path)
try:
    row = con.execute(
        "SELECT topic, updated_at FROM chat_sessions WHERE id = ?",
        (session_id,),
    ).fetchone()
finally:
    con.close()
print(row if row else "не найдена")
PY
fi
