#!/usr/bin/env bash
# Baixa a lista PassMark CPU Mark para var/passmark_cpu_list.json.
# Falha de rede não apaga o cache anterior.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m src.modules.bidding.passmark_sync
