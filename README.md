# apex-holding-core
Central Infrastructure, Automations, MCP Servers & Integrations for Apex Holding.

## Bidding dashboard

SaaS PNCP ops UI (**Apex Bidding Intelligence**) with a navigable left sidebar:

| View | Role |
|------|------|
| ◈ Dashboard | Executive KPIs from SQLite cache |
| ⌕ Radar de Licitações | Hybrid search (term, multi-UF / Brasil, município, macros) |
| ★ Minhas Favoritas | Saved favorites (**SQLite** via `/api/favorites`; one-time localStorage migrate) |
| ▤ Pipeline de Pregões | Kanban 5 estágios: Oportunidades · Análise de Edital & Margem · Em Cotação de Fornecedores · Proposta Enviada / Aguardando Pregão · Vencidas / Ganhas (**SQLite** via `/api/pipeline`) |
| ⚙ Configurações & Agentes | Slack webhook status (masked) + alert-rule stub |

Financial arbitration (qty × unit cost + market sources), unified Grok+local margin audit, Slack dispatch.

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
| `GET /` | SaaS shell — sidebar + Dashboard / Radar / Favoritas / Pipeline / Config |
| `GET /bidding/<id>` | Detail — arbitration panel, Auditar (Grok+local), Despachar Slack |
| `GET /api/bids` | Hybrid list (`search`, `uf`/`ufs` multi, `municipality`, dates, value, sort) |
| `GET /api/bids/<id>` | Single notice + `arbitration` |
| `GET /api/favorites` | List favoritas (SQLite) |
| `POST /api/favorites` | Add/remove (`action=add\|remove`, `control_number` + meta) |
| `POST /api/favorites/migrate` | One-shot localStorage → SQLite |
| `DELETE /api/favorites?control_number=` | Remove one |
| `DELETE /api/favorites/all` | Clear all |
| `GET /api/pipeline` | List Kanban cards + `by_stage` |
| `POST /api/pipeline` | Upsert/remove card (`stage`, meta) |
| `PATCH /api/pipeline` | Move card across columns |
| `POST /api/pipeline/migrate` | One-shot localStorage → SQLite |
| `GET /api/geo/municipalities?uf=` | MG=853 IBGE; other UFs=IBGE lite + cache; free text always OK |
| `GET /api/cache/overview` | SQLite KPIs (+ favorites/pipeline counts, closing today/tomorrow, propostas pendentes). Query `?interests=tecnologia,saude` filtra destaques por macros do Radar |
| `POST /api/cache/purge` | TTL purge (protects favorites/pipeline) |
| `GET /api/integrations` | Slack webhook **masked** + alert-rule metadata |
| `POST /api/audit` | Unified Grok JSON + local arbitrage. Needs `XAI_API_KEY`; **503** if missing (no silent SIM) |
| `POST /api/dispatch` | Slack opportunity summary. Needs `SLACK_WEBHOOK_URL`; 503 if missing |
| `GET /api/health` | Liveness + `pncp_mode` |

Radar: multi-select UFs (empty = **Brasil**). Dates **DD/MM/AAAA**; empty dates → no in-memory date filter. Hybrid: SQLite first → live PNCP on miss → upsert. HTTP timeout **30s**. Never silent `sim` fallback in live/auto.

### Background monitor (`auto_scanner`)

```bash
python3 -m src.modules.bidding.auto_scanner --dry-run
python3 -m src.modules.bidding.auto_scanner --keywords notebook impressora --uf SP --max-pages 2
```

Alerts when estimated margin **> 20%**.

### Local SQLite cache + sync worker

```bash
# Keywords + UF sweeps (BR/ALL = 27 UFs). Retries + lockfile + optional TTL purge.
python3 -m src.modules.bidding.pncp_sync_worker --keywords notebook ssd --ufs MG SP --max-pages 3
python3 -m src.modules.bidding.pncp_sync_worker --no-keywords --ufs BR --uf-max-pages 5 --purge

# Env-driven national sync
APEX_SYNC_UFS=BR APEX_SYNC_PURGE=1 python3 -m src.modules.bidding.pncp_sync_worker --max-pages 3
```

Example crontab (every 30 minutes):

```cron
*/30 * * * * cd /path/to/apex-holding-core && python3 -m src.modules.bidding.pncp_sync_worker --ufs MG SP RJ --max-pages 3 --purge >> /var/log/apex-pncp-sync.log 2>&1
```

### Env vars

| Env var | Effect |
|---------|--------|
| `APEX_PNCP_MODE=live` | **Default.** Real PNCP only. Failures → soft SQLite / 502–503 (no sim) |
| `APEX_PNCP_MODE=sim` / `APEX_PNCP_SIMULATE=1` | Simulated notices (offline/dev **only**) |
| `APEX_BIDDING_DB_PATH` | SQLite file (default `var/bidding_cache.sqlite3`) |
| `APEX_BIDDING_DB_DISABLE=1` | Skip SQLite local-first |
| `APEX_CACHE_TTL_DAYS` | Purge orphan notices older than N days (default **30**); favorites/pipeline protected |
| `APEX_CACHE_PURGE_ON_START=1` | Run TTL purge when dashboard starts |
| `APEX_SYNC_UFS` | Comma UFs for sync worker; `BR`/`ALL` = national |
| `APEX_SYNC_PURGE=1` | Purge after sync |
| `APEX_SYNC_LOCK_PATH` | Lockfile path (default `var/pncp_sync.lock`) |
| `XAI_API_KEY` | Required for `/api/audit` (503 if absent) |
| `SLACK_WEBHOOK_URL` | Slack dispatch |
| `APEX_SCANNER_KEYWORDS` | Default keywords for scanner/sync |
| `APEX_PUBLIC_BASE_URL` | Absolute detail links in Slack |
| `APEX_DASHBOARD_DEBUG=1` | Debug badge on list UI |

### Tests

```bash
python3 -m unittest discover -s tests -v
```
