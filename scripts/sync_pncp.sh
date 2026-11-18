#!/usr/bin/env bash
# Sincroniza o PNCP para o SQLite local. Pensado para cron.
# Exemplo a cada 30 minutos:
# */30 * * * * cd /caminho/apex-holding-core && ./scripts/sync_pncp.sh >> var/pncp-sync.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.."
UFS="${APEX_SYNC_UFS:-MG}"
exec python3 -m src.modules.bidding.pncp_sync_worker --ufs ${UFS//,/ } --max-pages "${APEX_SYNC_MAX_PAGES:-2}" --purge
