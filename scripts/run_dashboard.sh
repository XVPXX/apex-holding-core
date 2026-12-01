#!/usr/bin/env bash
# Sobe o dashboard em 127.0.0.1. Modo live é o padrão.
# A lista PassMark é opcional e não bloqueia a subida:
#   ./scripts/sync_passmark.sh
# Sem var/passmark_cpu_list.json, um processador nomeado fica em "verificar".
set -euo pipefail
cd "$(dirname "$0")/.."
export APEX_PNCP_MODE="${APEX_PNCP_MODE:-live}"
HOST="${1:-127.0.0.1}"
PORT="${2:-8080}"
exec python3 -m src.core.dashboard_app "$HOST" "$PORT"
