#!/usr/bin/env bash
# CMP-7 retention: once a day, delete traces older than 30 days.
# Cron example:
#   15 3 * * * cd /opt/oracool && ./scripts/trace-cache-purge.sh >> /var/log/sputnik-trace-purge.log 2>&1
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
LOCK_FILE="${TRACE_PURGE_LOCK:-/var/lock/sputnik-trace-purge.lock}"
exec flock -n "$LOCK_FILE" \
    docker compose exec -T api python -m packages.rag.trace_cache purge --days 30 "$@"
