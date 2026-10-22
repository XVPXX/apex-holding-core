# apex-holding-core
Central Infrastructure, Automations, MCP Servers & Integrations for Apex Holding.

## Bidding dashboard

Interactive PNCP licitações table (search, date, status):

```bash
python3 -m src.core.dashboard_app
# open http://127.0.0.1:8080
```

API: `GET /api/bids?data_inicial=YYYYMMDD&data_final=YYYYMMDD&search=&status=active|closed|all&it_only=1`
