#!/usr/bin/env bash
# Run the CMP-7 trace cache CLI inside the API container.
# The JSON files are written by the container (root), so this avoids host
# permission issues while keeping the cache outside the web root.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
exec docker compose exec -T api python -m packages.rag.trace_cache "$@"
