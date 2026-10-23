# apex-holding-core
Central Infrastructure, Automations, MCP Servers & Integrations for Apex Holding.

## Bidding dashboard

SaaS PNCP ops UI (**Apex Bidding Intelligence**): multisector hero search + explicit 27-UF select, favorites tab, macro-category chips, value/sort filters, financial arbitration (qty × unit cost + market sources), Grok margin audit, Slack dispatch.

```bash
python3 -m src.core.dashboard_app
# open http://127.0.0.1:8080
# detail: http://127.0.0.1:8080/bidding/<control_number>
```

Offline UI (recommended locally when PNCP returns 429):

```bash
APEX_PNCP_SIMULATE=1 python3 -m src.core.dashboard_app 0.0.0.0 8080
```

### Routes

| Route | Role |
|-------|------|
| `GET /` | List view — hero + UF select; tabs Explorar / Minhas Licitações Favoritas; no auto-fetch |
| `GET /bidding/<id>` | Detail view — full object, deadlines, **Painel de Arbitragem Financeira**, Auditar, Despachar Slack |
| `GET /api/bids` | Filtered list JSON (`search`, `uf`, `status`, `min_value`, `max_value`, `sort`, dates, optional `it_only`, `mode`) |
| `GET /api/bids/<id>` | Single notice JSON (full `object_text` + executive summary + `arbitration`) |
| `POST /api/audit` | Grok audit (3 points + margin %) + refreshed arbitration. Needs `XAI_API_KEY`; 503 if missing |
| `POST /api/dispatch` | Slack opportunity summary (link, value, margin, deadlines). Needs `SLACK_WEBHOOK_URL`; 503 if missing |
| `GET /api/health` | Liveness + `pncp_mode` |

List rows expose `executive_summary` (not the long raw object). Summaries use a fast heuristic by default (qty + product parsing) with disk/memory cache. Optional Grok summaries: `APEX_SUMMARY_GROK=1` (still cached; list stays fast after the first fill).

The list UI does **not** call `/api/bids` on open — metrics stay zeroed until Buscar, Enter, or a macro chip. **Data inicial** defaults empty (does not strangle results); **data final** defaults to today. Active bids (`recebendo_proposta`) with proposal closing date ≥ today. When `search` and/or `uf` is set, `/api/bids` calls the PNCP portal search API with native `?q=<term>` and `&uf=<UF>` (server-side state filter), scanning up to **5 pages**. Without search/UF, it uses `/contratacoes/proposta` with **`dataFinal` + optional `uf`/`q` only** (never `dataInicial`, which triggered government 400s). List/search is **multisector** (`it_only` default off; no “Somente TI” checkbox). Macro chips: Tecnologia & TI · Obras & Engenharia · Veículos & Autopeças · Saúde & Insumos · Serviços Gerais. `sort=close_asc` (urgent first) or `sort=value_desc`. Favorites in `localStorage`. Debug/logs badge only with `APEX_DASHBOARD_DEBUG=1`.

Arbitration: **Custo Total = Σ (Qtd × Preço Unitário)**; **Margem Bruta % = ((Valor Edital − Custo Total) / Valor Edital) × 100**. Detail panel lists consulted market sources (Kabum / Mercado Livre / Amazon — reference catalog URLs, not live purchase links).

### PNCP modes

| Env var | Effect |
|---------|--------|
| `APEX_PNCP_MODE=auto` | Default. Live + retries/cache; on hard failure → simulated data |
| `APEX_PNCP_MODE=live` | Live only. `APEX_PNCP_FALLBACK=1` allows sim fallback |
| `APEX_PNCP_MODE=cache` | Prefer cache; else sim |
| `APEX_PNCP_MODE=sim` / `APEX_PNCP_SIMULATE=1` | Local simulated notices |
| `PNCP_CACHE_TTL_SECONDS` / `PNCP_CACHE_DIR` | HTTP response cache |
| `APEX_SUMMARY_CACHE_DIR` / `APEX_SUMMARY_CACHE_TTL` | Executive summary cache |
| `APEX_DASHBOARD_DEBUG=1` | Show top debug/logs badge on the list UI |

### Tests

```bash
python3 -m unittest discover -s tests -v
```
