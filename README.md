# apex-holding-core

Infraestrutura e o dashboard de licitações PNCP (**Apex Bidding Intelligence**).

## Subir

```bash
chmod +x scripts/run_dashboard.sh
./scripts/run_dashboard.sh
# http://127.0.0.1:8080
```

O bind padrão é **127.0.0.1**. Modo PNCP padrão: `live`. Simulação só com `APEX_PNCP_MODE=sim`.

Fora de localhost o processo recusa subir sem `APEX_AUTH_TOKEN`. Com o token, o browser pede a senha uma vez (cookie) ou envia `Authorization: Bearer` / `X-Apex-Token`.

## Telas

| Tela | Função |
| --- | --- |
| Dashboard | KPIs do cache |
| Análise de Edital | Copiloto: link ou ID PNCP, PDF do termo de referência, dossiê |
| Radar | Busca nativa PNCP (termo, UF, município, modalidade, dispensa/pregão) |
| Favoritas | SQLite |
| Pipeline | 5 colunas, inclusive Em Cotação (custo de fornecedor) |
| Configurações | Perfil (CNAEs, sede, UFs, alíquota), Slack mascarado, alertas |

Cada edital recebe uma **relevância 0–100** contra o perfil ativo. O seed inicial (MEI, Muriaé/MG e a lista de CNAEs) só existe enquanto a tabela está vazia; Configurações grava outro perfil por cima. A busca e o `auto_scanner` leem esse registro, não um CNAE fixo no código.

## Margem

Preço de catálogo ou de busca web aparece como **estimativa de catálogo**. Isso não vira "Margem Alta" e não dispara Slack. A margem usada em alerta e viabilidade sai da cotação informada no detalhe (custo unitário + frete + alíquota do perfil). MEI usa o percentual configurável do perfil; ME troca o regime e o percentual na mesma tela.

## Rotas

| Rota | Papel |
| --- | --- |
| `GET /` e `GET /analise` | Shell |
| `GET /bidding/<id>` | Detalhe |
| `GET /api/bids` | Lista híbrida SQLite → PNCP |
| `GET /api/bids/<id>` | Dossiê. `live=1` ou `enrich=1` consulta o PNCP |
| `GET /api/profile` / `POST /api/profile` | Perfil ativo |
| `GET/POST /api/supplier-quotes` | Cotações de fornecedor |
| `POST /api/analise/process` | Copiloto |
| `POST /api/audit` | Grok. Sem `XAI_API_KEY` → 503 |
| `POST /api/dispatch` | Slack. Sem `SLACK_WEBHOOK_URL` → 503 |
| `GET /api/health` | `pncp_mode` |

Timeout HTTP do PNCP: 30s. Falha de rede no modo live devolve erro ou cache, sem cair em simulado.

## Scanner e sync

```bash
python3 -m src.modules.bidding.auto_scanner --dry-run
python3 -m src.modules.bidding.pncp_sync_worker --ufs MG --max-pages 2
```

Sem `--keywords` / `--uf`, o scanner usa os termos e as UFs do perfil e o limiar salvo. Alerta só com cotação de fornecedor acima do limiar.

## Variáveis

| Variável | Efeito |
| --- | --- |
| `APEX_PNCP_MODE` | `live` (padrão) ou `sim` |
| `APEX_AUTH_TOKEN` | Obrigatório se o host não for loopback |
| `APEX_BIDDING_DB_PATH` | SQLite (padrão `var/bidding_cache.sqlite3`) |
| `XAI_API_KEY` | Auditoria Grok |
| `SLACK_WEBHOOK_URL` | Dispatch |
| `APEX_TARGET_MARGIN_PCT` | Margem alvo em orçamento sigiloso (padrão 20) |
| `SERPER_API_KEY` | Preço web opcional; sem a chave fica o catálogo |

## Testes

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -q
```

O workflow `.github/workflows/tests.yml` roda o mesmo comando.

Branches já absorvidas e candidatas a exclusão no remoto: `docs/branches-to-delete.md`.
