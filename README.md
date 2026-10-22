# apex-holding-core
Central Infrastructure, Automations, MCP Servers & Integrations for Apex Holding.

## Bidding dashboard

Interactive PNCP licitações table (native search, date, status, audit):

```bash
python3 -m src.core.dashboard_app
# open http://127.0.0.1:8080
```

- `GET /api/bids?data_inicial=YYYYMMDD&data_final=YYYYMMDD&search=notebook&status=active|closed|all&it_only=1`  
  When `search` is set, the backend calls the PNCP portal search API with native `?q=<term>` (no local keyword scan of generic pages). Without `search`, it falls back to the open-proposals period scan.
- `POST /api/audit` — body JSON with the opportunity fields; Grok returns 3 critical points (Requisitos Técnicos, Prazos de Entrega, Riscos) plus estimated margin (max bid vs market). Requires `XAI_API_KEY`. Degrades with HTTP 503 and a clear error if the key is missing.

Optional query flag: `&mode=live|cache|sim|auto`

### Local / unstable PNCP mode

The PNCP public API often returns **HTTP 429**. The client retries with exponential backoff (respects `Retry-After` when present) and keeps a short-lived local disk cache under `$TMPDIR/apex-holding-pncp-cache` (override with `PNCP_CACHE_DIR`).

| Env var | Effect |
|---------|--------|
| `APEX_PNCP_MODE=auto` | Default. Live PNCP with retries+cache; on connection failure or exhausted 429 retries, fall back to **simulated** local data. |
| `APEX_PNCP_MODE=live` | Live only (cache still used by the HTTP client). Set `APEX_PNCP_FALLBACK=1` to allow sim fallback on hard failures. |
| `APEX_PNCP_MODE=cache` | Prefer cached responses; if nothing usable, use simulated data. |
| `APEX_PNCP_MODE=sim` | Never call PNCP — serve built-in simulated IT notices (best for offline/local UI work). |
| `APEX_PNCP_SIMULATE=1` | Shortcut for `sim`. |
| `PNCP_CACHE_TTL_SECONDS` | Cache TTL in seconds (default `300`). |
| `PNCP_CACHE_DIR` | Cache directory path. |

Example (offline UI):

```bash
APEX_PNCP_SIMULATE=1 python3 -m src.core.dashboard_app
```

Responses from `/api/bids` include `source` (`live` \| `cache` \| `sim`), `mode`, and optional `fallback_reason`.
