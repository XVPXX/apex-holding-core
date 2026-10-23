# apex-holding-core
Central Infrastructure, Automations, MCP Servers & Integrations for Apex Holding.

## Bidding dashboard

SaaS PNCP ops UI (**Apex Bidding Intelligence**) with a navigable left sidebar:

| View | Role |
|------|------|
| 🔍 Radar de Licitações | Advanced search (UF, term, value range) + macro-category chips |
| ⭐ Minhas Favoritas | Saved favorites (`localStorage`) |
| 📊 Pipeline de Pregões | Kanban: Identificada · Cotada · Proposta Enviada (`localStorage`) |
| ⚙️ Configurações & Agentes | Slack webhook status (masked) + alert-rule stub |

Financial arbitration (qty × unit cost + market sources), Grok margin audit, Slack dispatch.

```bash
# Production / Try Live — always LIVE (default)
APEX_PNCP_MODE=live python3 -m src.core.dashboard_app
# open http://127.0.0.1:8080
# detail: http://127.0.0.1:8080/bidding/<control_number>
```

Offline/dev UI only when you **explicitly** want simulated notices:

```bash
APEX_PNCP_MODE=sim python3 -m src.core.dashboard_app 0.0.0.0 8080
# or: APEX_PNCP_SIMULATE=1 python3 -m src.core.dashboard_app 0.0.0.0 8080
```

### Routes

| Route | Role |
|-------|------|
| `GET /` | SaaS shell — sidebar + Radar / Favoritas / Pipeline / Config |
| `GET /bidding/<id>` | Detail view — full object, deadlines, **Painel de Arbitragem Financeira**, Auditar, Despachar Slack |
| `GET /api/bids` | Filtered list JSON (`search`, `uf`, `status`, `min_value`, `max_value`, `sort`, dates, optional `it_only`, `mode`) |
| `GET /api/bids/<id>` | Single notice JSON (full `object_text` + executive summary + `arbitration`) |
| `GET /api/integrations` | Slack webhook **masked** status + alert-rule metadata (never full secret) |
| `POST /api/audit` | Grok audit (3 points + margin %) + refreshed arbitration. Needs `XAI_API_KEY`; 503 if missing |
| `POST /api/dispatch` | Slack opportunity summary (link, value, margin, deadlines). Needs `SLACK_WEBHOOK_URL`; 503 if missing |
| `GET /api/health` | Liveness + `pncp_mode` |

List rows expose `executive_summary` (not the long raw object). Summaries use a fast heuristic by default (qty + product parsing) with disk/memory cache. Optional Grok summaries: `APEX_SUMMARY_GROK=1` (still cached; list stays fast after the first fill).

The Radar UI does **not** call `/api/bids` on open — metrics stay zeroed until Buscar, Enter, or a macro chip. Date fields display **DD/MM/AAAA** and both **data inicial** and **data final** default **empty** (API still uses `YYYYMMDD` when set). In-memory date filtering runs **only** if the user types a date — empty fields never discard PNCP term results. Active bids (`recebendo_proposta`) with proposal closing date ≥ today. With a **search term**, `/api/bids` calls the PNCP portal search `?q=<term>` + optional `&uf=<UF>` (**no date params** — dates and min/max value are secondary in-memory filters), scanning up to **5 pages**. With **UF only** (no keyword), it paginates `/contratacoes/proposta?uf=<UF>&dataFinal=…&pagina=1..N` up to **10 pages** (never empty portal search). Without search/UF, same `/proposta` path with **`dataFinal` only** (never `dataInicial`; synthetic +60d `dataFinal` only for that HTTP call when form dates are empty). HTTP timeout default **30s**. Live/auto user traffic **never** falls back to `sim` mocks — PNCP failure returns HTTP **502/503**. List/search is **multisector** (`it_only` default off). Macro chips: Tecnologia & TI · Obras & Engenharia · Veículos & Autopeças · Saúde & Insumos · Serviços Gerais. `sort=close_asc` or `sort=value_desc`. Favorites + pipeline in `localStorage`. Debug badge: `APEX_DASHBOARD_DEBUG=1`.

Arbitration (`arbitrage_engine` + `market_pricing`): prefers **official PNCP items** via `GET /api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens` (control `cnpj-modalidade-sequencial/ano`). Per-item margin — `Margem = ((Valor_Estimado_Item − Custo_Mercado_Item) / Valor_Estimado_Item) × 100`. With official lines, lot margin — `((Valor Total Edital − Custo Total) / Valor Total Edital) × 100`. Never compare the full lot total to a single SKU cost. Market links are **product search URLs** (KaBuM! / Mercado Livre / Amazon) with the exact piece description (e.g. `Cartão de Memória 128GB 170MB/s`), never generic category pages; no live scrape — optional Grok assist via `APEX_PRICING_GROK=1`. Detail «Abrir no PNCP» → `https://pncp.gov.br/app/editais/{cnpj}/{ano}/{sequencial}`.

### Background monitor (`auto_scanner`)

Cron/CLI worker that scans PNCP for strategic keywords, estimates gross margin via `market_matcher`, and dispatches Slack alerts when estimated margin **> 20%**. Secrets only from env/settings (`SLACK_WEBHOOK_URL`).

```bash
# Dry-run (no Slack)
python3 -m src.modules.bidding.auto_scanner --dry-run

# Live alert run (needs SLACK_WEBHOOK_URL)
python3 -m src.modules.bidding.auto_scanner --keywords notebook impressora --uf SP --max-pages 2

# Optional: APEX_SCANNER_KEYWORDS=notebook,computador,software
# Optional: APEX_PUBLIC_BASE_URL=https://your-host  (detail links in Slack)
```

Example crontab (every hour):

```cron
0 * * * * cd /path/to/apex-holding-core && python3 -m src.modules.bidding.auto_scanner >> /var/log/apex-scanner.log 2>&1
```

### Local SQLite cache + sync worker

`GET /api/bids` reads the **local SQLite cache first** (target &lt; 50ms when populated). The background worker fills/updates the DB from live PNCP (timeout 30s, **no** silent `sim` fallback).

```bash
# Sync keywords (default strategic set) + optional UF sweeps
python3 -m src.modules.bidding.pncp_sync_worker --keywords notebook ssd --ufs MG SP --max-pages 3

# Only UF proposta pagination
python3 -m src.modules.bidding.pncp_sync_worker --no-keywords --ufs MG RJ --uf-max-pages 5

# Custom DB path
APEX_BIDDING_DB_PATH=/var/lib/apex/bidding_cache.sqlite3 \
  python3 -m src.modules.bidding.pncp_sync_worker --keywords notebook
```

Example crontab (every 30 minutes):

```cron
*/30 * * * * cd /path/to/apex-holding-core && python3 -m src.modules.bidding.pncp_sync_worker --ufs MG SP --max-pages 3 >> /var/log/apex-pncp-sync.log 2>&1
```

List/detail rows include `seconds_remaining` and `countdown_label` from official `proposal_close_at` / data de encerramento.

### PNCP modes

| Env var | Effect |
|---------|--------|
| `APEX_PNCP_MODE=live` | **Default (recommended).** Real PNCP only. Failures → HTTP 502/503 (no sim) |
| `APEX_PNCP_MODE=auto` | Live + disk cache on 429/connection; **never** sim |
| `APEX_PNCP_MODE=cache` | Prefer HTTP cache; still no silent sim on hard miss |
| `APEX_PNCP_MODE=sim` / `APEX_PNCP_SIMULATE=1` | Local simulated notices (offline/dev **only**) |
| `APEX_BIDDING_DB_PATH` | SQLite file for local notice cache (default `var/bidding_cache.sqlite3`) |
| `APEX_BIDDING_DB_DISABLE=1` | Skip SQLite local-first (force live PNCP path) |
| `APEX_SYNC_UFS` | Comma-separated UFs for `pncp_sync_worker` when `--ufs` omitted |
| `PNCP_CACHE_TTL_SECONDS` / `PNCP_CACHE_DIR` | HTTP response cache |
| `APEX_SUMMARY_CACHE_DIR` / `APEX_SUMMARY_CACHE_TTL` | Executive summary cache |
| `APEX_DASHBOARD_DEBUG=1` | Show top debug/logs badge on the list UI |

### Tests

```bash
python3 -m unittest discover -s tests -v
```
