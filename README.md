# apex-holding-core

Infraestrutura e o dashboard de licitações PNCP (**Apex Bidding Intelligence**).

## Subir

```bash
chmod +x scripts/run_dashboard.sh scripts/sync_passmark.sh
./scripts/run_dashboard.sh
# http://127.0.0.1:8080
```

A lista de CPU Mark é separada da subida. Rode quando quiser pontuar um processador citado na oferta:

```bash
./scripts/sync_passmark.sh
# grava var/passmark_cpu_list.json
```

Se o site da PassMark não responder, o comando avisa e mantém o arquivo que já estava em `var/`. Sem esse cache, o requisito de PassMark fica em "verificar" e não vira preço.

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
| Configurações | Perfil, fornecedores, habilitação, exportação CSV, Slack e alertas |

Cada edital recebe uma **relevância 0–100** contra o perfil ativo. O seed inicial (MEI, Muriaé/MG e a lista de CNAEs) só existe enquanto a tabela está vazia; Configurações grava outro perfil por cima. A busca e o `auto_scanner` leem esse registro, não um CNAE fixo no código.

## Margem

Preço de catálogo ou de busca web aparece como **estimativa de catálogo**. Isso não vira "Margem Alta" e não dispara Slack. A margem de alerta sai da cotação do fornecedor (custo unitário + frete). No MEI o DAS é um valor mensal fixo e não entra na margem do edital. No ME/Simples a alíquota percentual incide sobre o valor do edital.

## Rotas

| Rota | Papel |
| --- | --- |
| `GET /` e `GET /analise` | Shell |
| `GET /bidding/<id>` | Detalhe |
| `GET /api/bids` | Lista híbrida SQLite → PNCP |
| `GET /api/bids/<id>` | Dossiê. `live=1` ou `enrich=1` consulta o PNCP |
| `GET /api/profile` / `POST /api/profile` | Perfil ativo |
| `GET/POST /api/supplier-quotes` | Histórico de cotações; a margem usa a menor |
| `GET/POST /api/suppliers` | Cadastro de fornecedores |
| `GET/POST /api/compliance` | Habilitação (CND, FGTS, CNDT, CCMEI) e validade |
| `GET /proposta/<id>` | Proposta comercial imprimível |
| `GET /api/export/favorites.csv` e `/api/export/pipeline.csv` | Exportação |
| `GET /api/sync/status` | Última sincronização do worker |
| `POST /api/deadlines/alert` | Slack dos prazos do pipeline; 503 sem webhook |
| `POST /api/analise/process` | Copiloto |
| `POST /api/audit` | Grok. Sem `XAI_API_KEY` → 503 |
| `POST /api/dispatch` | Slack. Sem `SLACK_WEBHOOK_URL` → 503 |
| `GET /api/health` | `pncp_mode` |

Timeout HTTP do PNCP: 30s. Falha de rede no modo live devolve erro ou cache, sem cair em simulado.

## Scanner e sync

```bash
python3 -m src.modules.bidding.auto_scanner --dry-run
./scripts/sync_pncp.sh
# ou: python3 -m src.modules.bidding.pncp_sync_worker --ufs MG --max-pages 2 --purge
# cron: */30 * * * * cd /caminho/apex-holding-core && ./scripts/sync_pncp.sh >> var/pncp-sync.log 2>&1
```

Sem `--keywords` / `--uf`, o scanner usa os termos e as UFs do perfil e o limiar salvo. Alerta só com cotação de fornecedor acima do limiar. O fim do sync grava data e status; o Dashboard e Configurações mostram essa linha.

Fornecedores, cotações, documentos de habilitação e prazos do pipeline ficam no mesmo SQLite do perfil. Documento vencido aparece no Dashboard e bloqueia o aviso no edital. A proposta em `/proposta/<id>` usa o perfil e a melhor cotação de cada item; o navegador imprime ou salva o PDF.

## Variáveis

| Variável | Efeito |
| --- | --- |
| `APEX_PNCP_MODE` | `live` (padrão) ou `sim` |
| `APEX_AUTH_TOKEN` | Obrigatório se o host não for loopback |
| `APEX_BIDDING_DB_PATH` | SQLite (padrão `var/bidding_cache.sqlite3`) |
| `XAI_API_KEY` | Auditoria Grok |
| `SLACK_WEBHOOK_URL` | Dispatch |
| `APEX_TARGET_MARGIN_PCT` | Margem alvo em orçamento sigiloso (padrão 20) |
| `SERPER_API_KEY` | Google Shopping (https://serper.dev). A conta nova tem 2.500 consultas grátis, sem cartão. Com a chave, cada oferta é conferida contra o checklist e só um produto compatível vira preço. Sem a chave, o detalhe mostra o link de busca e não inventa preço. Veja `.env.example`. |
| `APEX_PASSMARK_CACHE` | Caminho do cache gerado por `./scripts/sync_passmark.sh` (padrão `var/passmark_cpu_list.json`) |

## Testes

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -q
```

O workflow `.github/workflows/tests.yml` roda o mesmo comando.

Branches já absorvidas e candidatas a exclusão no remoto: `docs/branches-to-delete.md`.
