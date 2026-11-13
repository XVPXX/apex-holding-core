"""Testes unitários do módulo de licitações. Não chama PNCP, x.ai nem Slack."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

from src.modules.bidding.analyzer import (
    EditalAudit,
    analyze_opportunities,
    audit_edital_margin,
    compute_margin_pct,
    parse_audit_response,
)
from src.modules.bidding.filters import filter_it_opportunities, select_best_opportunities
from src.modules.bidding.arbitrage_engine import (
    PROPORTIONAL_COST_LABEL,
    PROPORTIONAL_COST_RATIO,
    compute_item_margin_pct,
    evaluate_lot_arbitrage,
    isolate_lot_items,
    isolate_official_items,
    proportional_market_cost,
)
from src.modules.bidding.market_matcher import (
    arbitration_from_audit,
    build_arbitration_panel,
    classify_viability,
    estimate_acquisition_cost,
    is_category_url,
    panel_to_dict,
)
from src.modules.bidding.market_pricing import (
    build_product_search_links,
    extract_product_attributes,
    product_search_query,
    resolve_market_quote,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BRAZIL_UFS,
    DEEP_QUERY_MAX_PAGES,
    DEFAULT_HTTP_TIMEOUT,
    ITENS_URL_TEMPLATE,
    PROPOSTA_MAX_PAGES,
    PROPOSTA_URL,
    SEARCH_URL,
    BiddingNotice,
    PncpClient,
    PncpConnectionError,
    PncpError,
    PncpLotItem,
    PncpRateLimitError,
    PncpResponseCache,
    compute_backoff_seconds,
    edital_public_url_for_control,
    filter_active_notices,
    parse_control_number,
    parse_lot_items,
    parse_retry_after,
    parse_search_notice,
    short_item_label,
)

PMMG_CONTROL = "16695025000197-1-001135/2026"
PMMG_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "pmmg_1135_2026_itens.json"
)
from src.modules.bidding.slack_notifier import (
    dispatch_opportunity_to_slack,
    format_opportunity_summary,
)
from src.modules.grok_client import GrokCompletion
from src.modules.orchestrator import Orchestrator
from src.utils.slack import SlackLevel


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BRASILIA)


def _notice(
    control: str,
    objeto: str,
    *,
    value: str | None = "1000.00",
    close_at: str | None = None,
    open_at: str | None = None,
) -> BiddingNotice:
    if close_at is None:
        close_at = (date.today() + timedelta(days=24)).isoformat() + "T18:00:00"
    if open_at is None:
        open_at = "2026-10-01T08:00:00"
    return BiddingNotice(
        control_number=control,
        object_text=objeto,
        estimated_value=Decimal(value) if value is not None else None,
        proposal_open_at=_at(open_at),
        proposal_close_at=_at(close_at),
        agency_name="Órgão Teste",
        uf="SP",
        modality_name="Pregão",
    )


class _Response:
    def __init__(
        self,
        status_code: int,
        payload: dict | list | None = None,
        *,
        invalid_json: bool = False,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
    ):
        self.status_code = status_code
        self._payload = payload
        self._invalid_json = invalid_json
        self.headers = headers or {}
        if content is not None:
            self.content = content
        elif payload is None and status_code == 204:
            self.content = b""
        elif status_code == 429 and payload is None:
            self.content = b"Too Many Requests"
        elif isinstance(payload, list):
            self.content = b"[]"
        else:
            self.content = b"{}"

    def json(self) -> dict | list:
        if self._invalid_json:
            raise ValueError("invalid")
        if self._payload is None:
            return {}
        return self._payload


class _Session:
    def __init__(self, handler):
        self.calls: list[dict] = []
        self._handler = handler

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append(
            {"url": url, "params": params, "timeout": timeout, "headers": headers}
        )
        try:
            return self._handler(params, url=url)
        except TypeError:
            return self._handler(params)


class _Xai:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.tokens: list[int] = []

    def complete(self, prompt: str, *, system: str | None = None, max_completion_tokens: int = 256):
        self.prompts.append(prompt)
        self.tokens.append(max_completion_tokens)
        return GrokCompletion(
            id="cmp-1",
            model="grok-4.7",
            text="Viabilidade alta. Margem estimada condicionada ao edital.",
            raw={"id": "cmp-1"},
        )


class _Slack:
    def __init__(self) -> None:
        self.statuses: list[tuple] = []
        self.errors: list[tuple] = []

    def send_status(self, title: str, message: str, *, level: SlackLevel) -> None:
        self.statuses.append((title, message, level))

    def send_error(self, title: str, error: BaseException | str, *, context: str | None = None) -> None:
        self.errors.append((title, str(error), context))


class _Pncp:
    def __init__(self, scan) -> None:
        self.scan = scan
        self.calls: list[tuple] = []

    def consultar_periodo(
        self,
        data_final: str,
        *,
        q: str = "",
        uf: str | None = None,
        tamanho_pagina: int = 10,
        data_inicial: str | None = None,
        **_kwargs,
    ):
        self.calls.append((data_inicial or "", data_final, tamanho_pagina, q, uf or ""))
        return self.scan


class PncpClientTests(unittest.TestCase):
    def test_brazil_ufs_has_twenty_seven(self) -> None:
        self.assertEqual(len(BRAZIL_UFS), 27)
        self.assertEqual(BRAZIL_UFS[0], "AC")
        self.assertEqual(BRAZIL_UFS[-1], "TO")
        self.assertIn("SP", BRAZIL_UFS)
        self.assertIn("DF", BRAZIL_UFS)

    def test_default_http_timeout_is_aggressive(self) -> None:
        self.assertEqual(DEFAULT_HTTP_TIMEOUT, 8.0)
        client = PncpClient(use_cache=False)
        self.assertEqual(client._timeout, 8.0)

    def test_uf_only_proposta_pagination_builds_sequential_pages(self) -> None:
        """UF sem keyword: pagina `/contratacoes/proposta` 1..N até PROPOSTA_MAX_PAGES."""

        def handler(params):
            self.assertEqual(params["uf"], "MG")
            self.assertEqual(params["dataFinal"], "20261121")
            self.assertNotIn("dataInicial", params)
            self.assertNotIn("q", params)
            page = int(params["pagina"])
            return _Response(
                200,
                {
                    "data": [
                        {
                            "numeroControlePNCP": f"MG-{page}",
                            "objetoCompra": f"Item página {page}",
                            "unidadeOrgao": {"ufSigla": "MG"},
                        }
                    ],
                    "totalPaginas": 12,
                    "paginasRestantes": max(0, 12 - page),
                    "numeroPagina": page,
                    "totalRegistros": 12,
                },
            )

        session = _Session(handler)
        scan = PncpClient(session, use_cache=False).consultar_periodo(
            "20261121",
            uf="MG",
            tamanho_pagina=10,
            max_pages=PROPOSTA_MAX_PAGES,
        )
        self.assertEqual(PROPOSTA_MAX_PAGES, 10)
        self.assertEqual(scan.pages_read, 10)
        self.assertTrue(scan.truncated)
        self.assertEqual(
            [item.control_number for item in scan.items],
            [f"MG-{i}" for i in range(1, 11)],
        )
        self.assertEqual(len(session.calls), 10)
        self.assertEqual(
            [call["params"]["pagina"] for call in session.calls],
            list(range(1, 11)),
        )
        self.assertTrue(all(call["url"] == PROPOSTA_URL for call in session.calls))
        self.assertEqual(session.calls[0]["timeout"], DEFAULT_HTTP_TIMEOUT)

    def test_proposta_sends_data_final_uf_q_without_data_inicial(self) -> None:
        session = _Session(
            lambda params: _Response(
                200,
                {
                    "data": [
                        {
                            "numeroControlePNCP": "123",
                            "objetoCompra": "Notebook",
                            "valorTotalEstimado": 10.5,
                            "orgaoEntidade": {"razaoSocial": "Órgão"},
                            "unidadeOrgao": {"ufSigla": "RJ"},
                        }
                    ],
                    "totalRegistros": 1,
                    "totalPaginas": 1,
                    "numeroPagina": 1,
                    "paginasRestantes": 0,
                    "empty": False,
                },
            )
        )
        page = PncpClient(session, use_cache=False).consultar_propostas(
            "20261022",
            q="notebook",  # ignorado no OpenAPI de /proposta
            uf="RJ",
            pagina=2,
            tamanho_pagina=10,
            codigo_modalidade=8,
            codigo_municipio_ibge=3304557,
            valor_maximo=20000,
        )

        self.assertEqual(session.calls[0]["url"], PROPOSTA_URL)
        params = session.calls[0]["params"]
        self.assertEqual(
            params,
            {
                "dataFinal": "20261022",
                "uf": "RJ",
                "pagina": 2,
                "tamanhoPagina": 10,
                "codigoModalidadeContratacao": 8,
                "codigoMunicipioIbge": 3304557,
                "valorMaximo": "20000.00",
            },
        )
        self.assertNotIn("q", params)
        self.assertNotIn("dataInicial", params)
        self.assertEqual(page.items[0].control_number, "123")
        self.assertEqual(page.items[0].estimated_value, Decimal("10.5"))
        self.assertEqual(page.items[0].uf, "RJ")

    def test_rejects_invalid_dates_before_request(self) -> None:
        session = _Session(lambda params: _Response(200, {"data": []}))
        client = PncpClient(session, use_cache=False)
        with self.assertRaises(PncpError):
            client.consultar_propostas("2026-10-01")
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261340")
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261022", pagina=0)
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261022", tamanho_pagina=101)
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261022", uf="XX")
        self.assertEqual(session.calls, [])

    def test_connection_failure(self) -> None:
        class Down:
            def get(self, *args, **kwargs):
                raise requests.ConnectionError("offline")

        with self.assertRaises(PncpConnectionError):
            PncpClient(Down(), use_cache=False).consultar_propostas("20261022")

    def test_http_error_and_empty_page(self) -> None:
        denied = _Session(lambda params: _Response(500, {"message": "erro"}))
        with self.assertRaises(PncpError) as caught:
            PncpClient(denied, use_cache=False).consultar_propostas("20261022")
        self.assertEqual(caught.exception.status_code, 500)

        empty = _Session(lambda params: _Response(204))
        page = PncpClient(empty, use_cache=False).consultar_propostas("20261022")
        self.assertEqual(page.items, [])
        self.assertTrue(page.empty)

    def test_walks_pages_and_marks_truncation(self) -> None:
        def handler(params):
            page = params["pagina"]
            self.assertEqual(params["dataFinal"], "20261022")
            self.assertEqual(params["dataInicial"], "20261001")
            return _Response(
                200,
                {
                    "data": [{"numeroControlePNCP": str(page), "objetoCompra": "item"}],
                    "totalPaginas": 3,
                    "paginasRestantes": 3 - page,
                    "numeroPagina": page,
                    "totalRegistros": 3,
                },
            )

        scan = PncpClient(_Session(handler), max_pages=2, use_cache=False).consultar_periodo(
            "20261022",
            tamanho_pagina=10,
            data_inicial="20261001",
        )
        self.assertEqual([item.control_number for item in scan.items], ["1", "2"])
        self.assertTrue(scan.truncated)
        self.assertEqual(scan.pages_read, 2)

    def test_native_search_sends_q_param(self) -> None:
        session = _Session(
            lambda params: _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": "NB-1",
                            "description": "Aquisição de notebooks",
                            "orgao_nome": "Pref. Teste",
                            "uf": "SP",
                            "valor_total_estimado": 12000,
                            "modalidade_licitacao_nome": "Pregão",
                            "situacao_nome": "Divulgada no PNCP",
                            "item_url": "/compras/123/2026/1",
                            "data_fim_vigencia": "2026-11-30T18:00:00",
                        }
                    ],
                    "total": 1,
                },
            )
        )
        page = PncpClient(session, use_cache=False).buscar(
            "notebook",
            pagina=1,
            tamanho_pagina=10,
            # Datas passadas pelo caller são IGNORADAS quando há termo.
            data_inicio="20261001",
            data_fim="20261022",
        )
        self.assertEqual(session.calls[0]["url"], SEARCH_URL)
        self.assertEqual(session.calls[0]["params"]["q"], "notebook")
        self.assertEqual(session.calls[0]["params"]["status"], "recebendo_proposta")
        self.assertEqual(session.calls[0]["params"]["tam_pagina"], 10)
        self.assertNotIn("data_inicio", session.calls[0]["params"])
        self.assertNotIn("data_fim", session.calls[0]["params"])
        self.assertNotIn("tamanhoPagina", session.calls[0]["params"])
        self.assertEqual(page.items[0].control_number, "NB-1")
        self.assertEqual(page.items[0].matched_terms, ("notebook",))
        self.assertEqual(
            page.items[0].source_url,
            "https://pncp.gov.br/compras/123/2026/1",
        )

    def test_term_search_params_ssd_notebook_impressora_no_dates(self) -> None:
        """Contrato: termo → só q (+ uf); sem datas no HTTP; sanitize lower/strip."""
        from src.modules.bidding.pncp_client import sanitize_search_term

        cases = (
            ("ssd", None),
            ("notebook", None),
            ("impressora", None),
            ("SSD", "MG"),
            ("  Notebook ", "mg"),
            ("IMPRESSORA", "MG"),
        )
        for raw_term, uf in cases:
            with self.subTest(term=raw_term, uf=uf):
                expected_q = sanitize_search_term(raw_term)
                session = _Session(
                    lambda params, eq=expected_q, euf=(uf or "").upper(): _Response(
                        200,
                        {
                            "items": [
                                {
                                    "numero_controle_pncp": f"{eq.upper()}-1",
                                    "description": f"Aquisição de {eq}",
                                    "uf": euf or "SP",
                                    "data_fim_vigencia": "2026-12-15T18:00:00",
                                    "valor_total_estimado": 15000,
                                }
                            ],
                            "total": 1,
                        },
                    )
                )
                page = PncpClient(session, use_cache=False).buscar(
                    raw_term,
                    uf=uf,
                    pagina=1,
                    tamanho_pagina=10,
                    data_inicio="20261001",
                    data_fim="20261022",
                    today=datetime(2026, 10, 22).date(),
                )
                params = session.calls[0]["params"]
                self.assertEqual(params["q"], expected_q)
                self.assertNotIn("data_inicio", params)
                self.assertNotIn("data_fim", params)
                self.assertEqual(params["status"], "recebendo_proposta")
                if uf:
                    self.assertEqual(params["uf"], uf.upper())
                else:
                    self.assertNotIn("uf", params)
                self.assertEqual(len(page.items), 1)
                self.assertTrue(page.items[0].control_number)

    def test_sanitize_search_term(self) -> None:
        from src.modules.bidding.pncp_client import sanitize_search_term

        self.assertEqual(sanitize_search_term("  SSD  "), "ssd")
        self.assertEqual(sanitize_search_term("NoteBook"), "notebook")
        self.assertEqual(sanitize_search_term("  impressora   laser "), "impressora laser")
        self.assertEqual(sanitize_search_term(""), "")
        # Acentos removidos antes do HTTP — "memória" no site = q=memoria na API.
        self.assertEqual(sanitize_search_term("memória"), "memoria")
        self.assertEqual(sanitize_search_term("  Memória RAM "), "memoria ram")
        self.assertEqual(sanitize_search_term("AÇÃO"), "acao")

    def test_buscar_periodo_parallel_fetches_pages_and_logs_url(self) -> None:
        """Radar live: páginas 1..3 em paralelo, tam_pagina=50, q sem acento."""
        from src.modules.bidding.pncp_client import (
            LIVE_SEARCH_MAX_PAGES,
            LIVE_SEARCH_PAGE_SIZE,
            SEARCH_URL,
            format_pncp_request_url,
        )

        def handler(params):
            self.assertEqual(params["q"], "memoria")
            self.assertEqual(params["tam_pagina"], LIVE_SEARCH_PAGE_SIZE)
            page = int(params["pagina"])
            return _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": f"MEM-{page}-{i}",
                            "description": f"Memória DDR4 página {page} item {i}",
                            "uf": "MG",
                            "data_fim_vigencia": "2026-12-15T18:00:00",
                        }
                        for i in range(1, 3)
                    ],
                    "total": 1345,
                },
            )

        session = _Session(handler)
        scan = PncpClient(session, use_cache=False).buscar_periodo(
            "memória",
            tamanho_pagina=LIVE_SEARCH_PAGE_SIZE,
            max_pages=LIVE_SEARCH_MAX_PAGES,
            parallel=True,
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(len(session.calls), LIVE_SEARCH_MAX_PAGES)
        pages = sorted(call["params"]["pagina"] for call in session.calls)
        self.assertEqual(pages, [1, 2, 3])
        self.assertEqual(len(scan.items), 6)
        self.assertEqual(scan.total_records, 1345)
        sample = format_pncp_request_url(SEARCH_URL, session.calls[0]["params"])
        self.assertIn("q=memoria", sample)
        self.assertIn(f"tam_pagina={LIVE_SEARCH_PAGE_SIZE}", sample)
        self.assertTrue(sample.startswith(SEARCH_URL))

    def test_native_search_requires_query_or_uf(self) -> None:
        session = _Session(lambda params: _Response(200, {"items": [], "total": 0}))
        with self.assertRaises(PncpError):
            PncpClient(session, use_cache=False).buscar("  ")
        self.assertEqual(session.calls, [])

    def test_native_search_sends_uf_param(self) -> None:
        session = _Session(
            lambda params: _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": "MG-1",
                            "description": "Notebooks MG",
                            "uf": "MG",
                            "data_fim_vigencia": "2026-11-30T18:00:00",
                        }
                    ],
                    "total": 1,
                },
            )
        )
        page = PncpClient(session, use_cache=False).buscar(
            "notebook",
            uf="mg",
            pagina=1,
            tamanho_pagina=10,
        )
        self.assertEqual(session.calls[0]["params"]["uf"], "MG")
        self.assertEqual(session.calls[0]["params"]["q"], "notebook")
        self.assertEqual(page.items[0].uf, "MG")

    def test_native_search_uf_only_omits_q(self) -> None:
        session = _Session(
            lambda params: _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": "MG-2",
                            "description": "Impressoras",
                            "uf": "MG",
                            "data_fim_vigencia": "2026-12-01T18:00:00",
                        }
                    ],
                    "total": 1,
                },
            )
        )
        page = PncpClient(session, use_cache=False).buscar(uf="MG", pagina=1)
        self.assertEqual(session.calls[0]["params"]["uf"], "MG")
        self.assertNotIn("q", session.calls[0]["params"])
        self.assertEqual(session.calls[0]["params"]["status"], "recebendo_proposta")
        self.assertEqual(page.items[0].control_number, "MG-2")

    def test_buscar_periodo_scans_up_to_five_pages(self) -> None:
        def handler(params):
            page = int(params["pagina"])
            return _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": f"P{page}",
                            "description": f"Notebook página {page}",
                            "uf": "MG",
                            "data_fim_vigencia": "2026-12-15T18:00:00",
                        }
                    ],
                    "total": 80,
                    "totalPaginas": 8,
                },
            )

        session = _Session(handler)
        scan = PncpClient(session, use_cache=False).buscar_periodo(
            "notebook",
            uf="MG",
            tamanho_pagina=10,
        )
        self.assertEqual(DEEP_QUERY_MAX_PAGES, 5)
        self.assertEqual(scan.pages_read, 5)
        self.assertTrue(scan.truncated)
        self.assertEqual(
            [item.control_number for item in scan.items],
            ["P1", "P2", "P3", "P4", "P5"],
        )
        self.assertEqual(len(session.calls), 5)
        self.assertTrue(all(call["params"].get("uf") == "MG" for call in session.calls))
        self.assertEqual(scan.total_records, 80)

    def test_buscar_defaults_active_closing_on_or_after_today(self) -> None:
        session = _Session(
            lambda params: _Response(
                200,
                {
                    "items": [
                        {
                            "numero_controle_pncp": "OPEN",
                            "description": "Notebook ativo",
                            "uf": "SP",
                            "data_fim_vigencia": "2026-10-30T18:00:00",
                        },
                        {
                            "numero_controle_pncp": "CLOSED",
                            "description": "Notebook encerrado",
                            "uf": "SP",
                            "data_fim_vigencia": "2026-10-01T18:00:00",
                        },
                    ],
                    "total": 2,
                },
            )
        )
        page = PncpClient(session, use_cache=False).buscar(
            "notebook",
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(session.calls[0]["params"]["status"], "recebendo_proposta")
        self.assertEqual([item.control_number for item in page.items], ["OPEN"])

    def test_filter_active_notices_closing_date(self) -> None:
        today = datetime(2026, 10, 22).date()
        open_n = _notice("A", "notebook", close_at="2026-10-22T18:00:00")
        closed_n = _notice("B", "notebook", close_at="2026-10-21T18:00:00")
        kept = filter_active_notices([open_n, closed_n], today=today)
        self.assertEqual([item.control_number for item in kept], ["A"])

    def test_parse_search_notice_maps_fields(self) -> None:
        notice = parse_search_notice(
            {
                "numero_controle_pncp": "X-9",
                "description": "Nobreaks",
                "orgao_nome": "Órgão",
                "uf": "RJ",
                "valor_total_estimado": "99.5",
                "data_inicio_vigencia": "2026-10-01T08:00",
                "data_fim_vigencia": "2026-10-30T18:00",
            },
            query="nobreak",
        )
        self.assertEqual(notice.control_number, "X-9")
        self.assertEqual(notice.estimated_value, Decimal("99.5"))
        self.assertEqual(notice.matched_terms, ("nobreak",))
        self.assertIsNotNone(notice.proposal_close_at)


class RateLimitAndCacheTests(unittest.TestCase):
    def test_parse_retry_after_seconds_and_http_date(self) -> None:
        self.assertEqual(parse_retry_after("2.5"), 2.5)
        self.assertIsNone(parse_retry_after(""))
        self.assertIsNone(parse_retry_after(None))
        # Fixed HTTP-date relative to a known epoch
        delay = parse_retry_after(
            "Thu, 01 Jan 1970 00:00:10 GMT",
            now=0.0,
        )
        self.assertEqual(delay, 10.0)

    def test_compute_backoff_respects_cap_and_retry_after(self) -> None:
        self.assertEqual(compute_backoff_seconds(0, base=1.0, cap=30.0), 1.0)
        self.assertEqual(compute_backoff_seconds(1, base=1.0, cap=30.0), 2.0)
        self.assertEqual(compute_backoff_seconds(10, base=1.0, cap=8.0), 8.0)
        self.assertEqual(
            compute_backoff_seconds(0, base=1.0, cap=30.0, retry_after=5.0),
            5.0,
        )

    def test_retries_on_429_with_backoff_then_succeeds(self) -> None:
        sleeps: list[float] = []
        responses = [
            _Response(429, headers={"Retry-After": "3"}),
            _Response(429, headers={"Retry-After": "1"}),
            _Response(
                200,
                {
                    "data": [{"numeroControlePNCP": "ok", "objetoCompra": "notebook"}],
                    "totalPaginas": 1,
                    "paginasRestantes": 0,
                    "numeroPagina": 1,
                    "totalRegistros": 1,
                },
            ),
        ]

        def handler(_params):
            return responses.pop(0)

        page = PncpClient(
            _Session(handler),
            use_cache=False,
            max_retries=3,
            backoff_base=1.0,
            backoff_cap=30.0,
            sleeper=sleeps.append,
        ).consultar_propostas("20261022")

        self.assertEqual(page.items[0].control_number, "ok")
        self.assertEqual(page.source, "live")
        self.assertEqual(sleeps, [3.0, 2.0])  # max(1,3)=3 then max(2,1)=2

    def test_exhausted_429_raises_rate_limit_error(self) -> None:
        sleeps: list[float] = []
        session = _Session(lambda _p: _Response(429, headers={"Retry-After": "1"}))
        with self.assertRaises(PncpRateLimitError) as caught:
            PncpClient(
                session,
                use_cache=False,
                max_retries=2,
                sleeper=sleeps.append,
            ).consultar_propostas("20261022")
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(len(sleeps), 2)

    def test_cache_hit_avoids_network_and_429_fallback_uses_cache(
        self,
    ) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            cache = PncpResponseCache(Path(tmp), ttl_seconds=600)
            payload = {
                "data": [{"numeroControlePNCP": "cached", "objetoCompra": "notebook"}],
                "totalPaginas": 1,
                "paginasRestantes": 0,
                "numeroPagina": 1,
                "totalRegistros": 1,
            }
            live = _Session(
                lambda _p: _Response(200, payload),
            )
            client = PncpClient(
                live,
                cache=cache,
                use_cache=True,
                max_retries=0,
                sleeper=lambda _s: None,
            )
            first = client.consultar_propostas("20261022")
            self.assertEqual(first.source, "live")
            self.assertEqual(first.items[0].control_number, "cached")

            limited = _Session(lambda _p: _Response(429, headers={"Retry-After": "9"}))
            fallback = PncpClient(
                limited,
                cache=cache,
                use_cache=True,
                max_retries=0,
                sleeper=lambda _s: None,
            )
            second = fallback.consultar_propostas("20261022")
            self.assertEqual(second.source, "cache")
            self.assertEqual(second.items[0].control_number, "cached")

    def test_expired_cache_is_ignored(self) -> None:
        import tempfile
        import time
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            cache = PncpResponseCache(Path(tmp), ttl_seconds=1)
            params = {
                "dataFinal": "20261022",
                "pagina": 1,
                "tamanhoPagina": 10,
            }
            cache.put(PROPOSTA_URL, params, {"data": []})
            path = cache._path_for(PROPOSTA_URL, params)
            older = time.time() - 10
            os_utime = __import__("os").utime
            os_utime(path, (older, older))
            self.assertIsNone(cache.get(PROPOSTA_URL, params))


class FilterTests(unittest.TestCase):
    def test_keeps_only_it_terms_and_open_windows(self) -> None:
        notices = [
            _notice("nb", "Aquisição de notebooks e no-break"),
            _notice("sw", "Renovação de licença de software"),
            _notice("ti", "EQUIPAMENTOS DE TI para o datacenter"),
            _notice("pc", "Manutenção de computadores"),
            _notice("pr", "Contrato de impressoras"),
            _notice("no", "Cadeiras e material de expediente"),
            _notice("partial", "Sistema computadorizado de ponto"),
            _notice("old", "Notebook", close_at="2026-09-01T10:00:00"),
            _notice("future", "Notebook", open_at="2026-11-01T10:00:00", close_at="2026-11-20T10:00:00"),
        ]
        selected = filter_it_opportunities(
            notices,
            start=datetime(2026, 10, 1).date(),
            end=datetime(2026, 10, 22).date(),
            today=datetime(2026, 10, 22).date(),
        )
        controls = [item.control_number for item in selected]
        self.assertEqual(controls, ["nb", "sw", "ti", "pc", "pr"])
        self.assertEqual(selected[0].matched_terms, ("notebook", "nobreak"))
        self.assertEqual(selected[1].matched_terms, ("licença de software",))
        self.assertEqual(selected[2].matched_terms, ("equipamentos de TI",))

    def test_ranks_by_estimated_value(self) -> None:
        ranked = select_best_opportunities(
            [
                _notice("low", "notebook", value="10"),
                _notice("high", "notebook", value="5000"),
                _notice("mid", "notebook", value="800"),
            ],
            limit=2,
        )
        self.assertEqual([item.control_number for item in ranked], ["high", "mid"])


class ArbitrationPanelTests(unittest.TestCase):
    def test_estimate_acquisition_cost_from_qty_products(self) -> None:
        estimate = estimate_acquisition_cost("Aquisição de 10 notebooks e 2 nobreaks")
        self.assertIsNotNone(estimate.total_cost)
        assert estimate.total_cost is not None
        # 10 * 4500 + 2 * 1800 = 48600
        self.assertEqual(estimate.total_cost, Decimal("48600.00"))
        self.assertEqual(len(estimate.line_items), 2)
        self.assertGreaterEqual(len(estimate.sources), 1)

    def test_qty_unit_cost_margin_for_printers_and_hds(self) -> None:
        # 10 impressoras × 2200 + 5 HDs × 450 = 22000 + 2250 = 24250
        estimate = estimate_acquisition_cost(
            "Aquisição de 10 impressoras e 5 HDs para laboratório"
        )
        self.assertEqual(estimate.total_cost, Decimal("24250.00"))
        self.assertEqual(len(estimate.line_items), 2)
        edital = Decimal("30000.00")
        # Margem = ((30000 - 24250) / 30000) × 100 = 19.166… → 19.17
        margin = compute_margin_pct(edital, estimate.total_cost)
        self.assertEqual(margin, Decimal("19.17"))
        panel = build_arbitration_panel(
            _notice(
                "ARB-HD",
                "Aquisição de 10 impressoras e 5 HDs para laboratório",
                value="30000.00",
            )
        )
        self.assertEqual(panel.estimated_acquisition_cost, Decimal("24250.00"))
        self.assertEqual(panel.estimated_gross_margin_pct, Decimal("19.17"))
        self.assertEqual(panel.viability, "cotacao")
        payload = panel_to_dict(panel)
        self.assertTrue(payload["market_sources"])
        # 1 winner link per SKU — no Kabum/ML/Amazon spam.
        self.assertLessEqual(len(payload["market_sources"]), len(panel.line_items))
        stores = {src["store_name"] for src in payload["market_sources"]}
        self.assertFalse(stores & {"Kabum", "Mercado Livre", "Amazon Brasil"})
        for src in payload["market_sources"]:
            self.assertTrue(str(src["url"]).startswith("https://"))
            note = src["note"].casefold()
            self.assertTrue(
                "menor preço" in note
                or "shopping" in note
                or "ampliada" in note
                or "serpapi" in note
            )

    def test_build_arbitration_panel_margin_and_viability_bands(self) -> None:
        notice = _notice(
            "ARB-1",
            "Aquisição de 10 notebooks",
            value="60000.00",
        )
        panel = build_arbitration_panel(notice)
        # custo 45000 → margem (60000-45000)/60000 = 25%
        self.assertEqual(panel.estimated_acquisition_cost, Decimal("45000.00"))
        self.assertEqual(panel.estimated_gross_margin_pct, Decimal("25.00"))
        # Catálogo não autoriza "Margem Alta".
        self.assertEqual(panel.viability, "cotacao")
        self.assertIn("Estimativa de catálogo", panel.viability_label)

        medium = build_arbitration_panel(
            _notice("ARB-2", "Aquisição de 10 notebooks", value="52000.00")
        )
        self.assertEqual(medium.viability, "cotacao")
        self.assertIn("Estimativa de catálogo", medium.viability_label)

        risk = build_arbitration_panel(
            _notice("ARB-3", "Aquisição de 10 notebooks", value="47000.00")
        )
        self.assertEqual(risk.viability, "cotacao")
        self.assertIn("Estimativa de catálogo", risk.viability_label)

    def test_classify_viability_thresholds(self) -> None:
        self.assertEqual(classify_viability(Decimal("20.00"))[0], "alta")
        self.assertEqual(classify_viability(Decimal("19.99"))[0], "media")
        self.assertEqual(classify_viability(Decimal("10.00"))[0], "media")
        self.assertEqual(classify_viability(Decimal("9.99"))[0], "risco")
        self.assertEqual(classify_viability(None)[0], "risco")

    def test_arbitration_from_grok_audit(self) -> None:
        notice = _notice("ARB-G", "Fornecimento de notebook", value="100000")
        audit = EditalAudit(
            control_number="ARB-G",
            requisitos_tecnicos="i5",
            prazos_entrega="30 dias",
            riscos="baixa",
            max_bid_value=Decimal("100000"),
            market_estimate=Decimal("70000"),
            estimated_margin_pct=Decimal("30.00"),
            margin_note="Grok ok",
            ok=True,
        )
        panel = arbitration_from_audit(notice, audit)
        self.assertEqual(panel.source, "grok")
        self.assertEqual(panel.estimated_acquisition_cost, Decimal("70000"))
        self.assertEqual(panel.estimated_gross_margin_pct, Decimal("30.00"))
        self.assertEqual(panel.viability, "cotacao")
        self.assertIn("catálogo", panel.viability_label.casefold())
        payload = panel_to_dict(panel)
        self.assertEqual(payload["viability"], "cotacao")
        self.assertEqual(payload["estimated_gross_margin_pct"], "30.00")

    def test_item_margin_zero_when_estimated_equals_market(self) -> None:
        """Item R$ 520 vs mercado R$ 520 → margem ~0% (não inflada pelo lote)."""
        margin = compute_item_margin_pct(Decimal("520.00"), Decimal("520.00"))
        self.assertEqual(margin, Decimal("0.00"))

        # Lote caro + SSD isolado a R$ 520: NÃO comparar lote ao SKU único.
        notice = _notice(
            "ARB-SSD0",
            "Aquisição de 1 SSD 500GB NVMe M.2 valor estimado R$ 520,00 "
            "e 1 equipamento fotográfico valor estimado R$ 10000,00",
            value="10520.00",
        )
        result = evaluate_lot_arbitrage(notice)
        ssd_lines = [line for line in result.line_items if line.product_key == "ssd"]
        self.assertEqual(len(ssd_lines), 1)
        ssd = ssd_lines[0]
        self.assertEqual(ssd.estimated_line_value, Decimal("520.00"))
        # Custo de mercado do SSD ≈ catálogo atributado; margem do SSD usa 520, não 10520.
        self.assertIsNotNone(ssd.market_line_cost)
        assert ssd.market_line_cost is not None
        self.assertLess(ssd.market_line_cost, Decimal("2000"))
        # Margem SSD = ((520 - market) / 520) — nunca ((10520 - market) / 10520).
        expected = compute_item_margin_pct(Decimal("520.00"), ssd.market_line_cost)
        self.assertEqual(ssd.margin_pct, expected)
        wrong_lot_vs_sku = compute_item_margin_pct(
            Decimal("10520.00"), ssd.market_line_cost
        )
        self.assertNotEqual(ssd.margin_pct, wrong_lot_vs_sku)
        # Caso canônico 520/520 → 0%
        self.assertEqual(
            compute_item_margin_pct(ssd.estimated_line_value, Decimal("520.00")),
            Decimal("0.00"),
        )

    def test_multi_item_lot_per_item_margin_not_lot_vs_single_sku(self) -> None:
        """Lote foto + SSD: isola cada linha; margem agregada ≠ lote vs só o SSD."""
        notice = _notice(
            "ARB-MULTI",
            "Aquisição de 1 equipamento fotográfico e 1 SSD 1TB SATA III 2.5",
            value="20000.00",
        )
        lines = isolate_lot_items(
            notice.object_text,
            lot_estimated_value=notice.estimated_value,
        )
        self.assertGreaterEqual(len(lines), 2)
        keys = {line.product_key for line in lines}
        self.assertIn("ssd", keys)
        self.assertTrue(
            "equipamento fotografico" in keys or "camera fotografica" in keys
        )
        ssd = next(line for line in lines if line.product_key == "ssd")
        self.assertIsNotNone(ssd.estimated_line_value)
        self.assertIsNotNone(ssd.market_line_cost)
        assert ssd.estimated_line_value is not None
        assert ssd.market_line_cost is not None
        # Valor estimado do SSD isolado << valor total do lote.
        self.assertLess(ssd.estimated_line_value, Decimal("15000.00"))
        self.assertEqual(
            ssd.margin_pct,
            compute_item_margin_pct(ssd.estimated_line_value, ssd.market_line_cost),
        )
        panel = build_arbitration_panel(notice)
        # Inflação clássica: (20000 - custo_ssd) / 20000 seria ~95%+.
        inflated = compute_item_margin_pct(
            Decimal("20000.00"), ssd.market_line_cost
        )
        self.assertIsNotNone(panel.estimated_gross_margin_pct)
        assert panel.estimated_gross_margin_pct is not None
        self.assertLess(panel.estimated_gross_margin_pct, inflated)
        # Prova: margem agregada bem abaixo do erro lote÷SKU único.
        self.assertGreater(inflated, Decimal("90.00"))
        self.assertLess(panel.estimated_gross_margin_pct, Decimal("70.00"))
        # Queries específicas, sem URL de categoria — 1 link ampliado por SKU.
        payload = panel_to_dict(panel)
        self.assertGreaterEqual(len(payload["market_sources"]), 1)
        self.assertLessEqual(len(payload["market_sources"]), len(panel.line_items))
        for src in payload["market_sources"]:
            self.assertFalse(is_category_url(src["url"]))
            self.assertNotIn("/hardware/ssd-2-5", src["url"])
            url = src["url"].casefold()
            self.assertTrue(
                "tbm=shop" in url
                or "google.com/search" in url
                or "shopping" in url
            )
            self.assertNotIn("kabum.com.br", url)
            self.assertNotIn("mercadolivre", url)
            self.assertNotIn("amazon.com.br/s?k=", url)


class MarketPricingTests(unittest.TestCase):
    def test_extract_ssd_attributes_and_product_search_urls(self) -> None:
        attrs = extract_product_attributes("SSD 500GB NVMe M.2")
        self.assertIsNotNone(attrs)
        assert attrs is not None
        self.assertEqual(attrs.product_family, "ssd")
        self.assertEqual(attrs.capacity, "500GB")
        self.assertEqual(attrs.interface, "NVMe")
        self.assertEqual(attrs.form_factor, "M.2")
        self.assertIn("500GB", attrs.query_string)
        self.assertIn("NVMe", attrs.query_string)

        sata = extract_product_attributes("SSD 1TB SATA III 2.5")
        self.assertIsNotNone(sata)
        assert sata is not None
        self.assertEqual(sata.capacity, "1TB")
        self.assertEqual(sata.interface, "SATA III")
        links = build_product_search_links(sata, unit_price=Decimal("520.00"))
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].store_name, "Google Shopping")
        for link in links:
            self.assertFalse(is_category_url(link.url))
            self.assertNotIn("/hardware/ssd-2-5", link.url)
            self.assertIn("tbm=shop", link.url)
            self.assertNotIn("kabum.com.br", link.url.casefold())
        quote = resolve_market_quote("SSD 500GB NVMe M.2")
        self.assertIsNotNone(quote)
        assert quote is not None
        self.assertFalse(quote.live_scrape)
        self.assertIsNotNone(quote.unit_price)
        self.assertEqual(len(quote.sources), 1)


class SlackDispatchTests(unittest.TestCase):
    def test_format_opportunity_summary_includes_margin_and_deadlines(self) -> None:
        notice = _notice(
            "SLK-1",
            "Aquisição de 10 notebooks",
            value="60000.00",
        )
        text = format_opportunity_summary(
            notice,
            detail_url="https://apex.example/bidding/SLK-1",
        )
        self.assertIn("SLK-1", text)
        self.assertIn("https://apex.example/bidding/SLK-1", text)
        self.assertIn("Margem bruta estimada", text)
        self.assertIn("Encerramento", text)
        self.assertIn((date.today() + timedelta(days=24)).isoformat(), text)

    def test_dispatch_posts_to_mocked_webhook(self) -> None:
        posted: list[tuple[str, dict]] = []

        def poster(url: str, payload: dict) -> None:
            posted.append((url, payload))

        notice = _notice("SLK-2", "Aquisição de 10 notebooks", value="60000")
        result = dispatch_opportunity_to_slack(
            notice,
            webhook_url="https://hooks.slack.com/services/T/B/XXX",
            public_base_url="https://apex.example",
            poster=poster,
        )
        self.assertTrue(result.ok)
        self.assertTrue(result.notified)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], "https://hooks.slack.com/services/T/B/XXX")
        body = posted[0][1]["blocks"][1]["text"]["text"]
        self.assertIn("SLK-2", body)
        self.assertIn("25.00%", body)

    def test_dispatch_graceful_without_webhook(self) -> None:
        import os
        from unittest.mock import patch

        from config.settings import Settings, get_settings

        notice = _notice("SLK-3", "Aquisição de notebooks", value="10000")
        previous = os.environ.pop("SLACK_WEBHOOK_URL", None)
        get_settings.cache_clear()
        empty = Settings(xai_api_key=None, slack_webhook_url=None)
        try:
            with patch(
                "src.modules.bidding.slack_notifier.get_settings",
                return_value=empty,
            ):
                result = dispatch_opportunity_to_slack(notice)
            self.assertFalse(result.ok)
            self.assertFalse(result.notified)
            self.assertIn("SLACK_WEBHOOK_URL", result.error or "")
        finally:
            if previous is not None:
                os.environ["SLACK_WEBHOOK_URL"] = previous
            get_settings.cache_clear()


class FlowTests(unittest.TestCase):
    def test_analyzer_sends_opportunities_to_xai(self) -> None:
        client = _Xai()
        analysis = analyze_opportunities([_notice("PNCP-9", "Fornecimento de notebook")], client)
        self.assertIn("PNCP-9", client.prompts[0])
        self.assertIn("viabilidade", client.prompts[0].casefold())
        self.assertIn("margem", client.prompts[0].casefold())
        self.assertGreater(client.tokens[0], 256)
        self.assertIn("Viabilidade alta", analysis.text)

    def test_audit_edital_margin_parses_json_and_computes_margin(self) -> None:
        class AuditXai:
            def complete(self, prompt, *, system=None, max_completion_tokens=256):
                return GrokCompletion(
                    id="aud-1",
                    model="grok-4.7",
                    text=(
                        '{"requisitos_tecnicos":"SSD NVMe",'
                        '"prazos_entrega":"30 dias",'
                        '"riscos":"Penalidade por atraso",'
                        '"market_estimate_brl":80000,'
                        '"margin_note":"ok"}'
                    ),
                    raw={"id": "aud-1"},
                )

        audit = audit_edital_margin(
            _notice("PNCP-A", "Notebooks corporativos", value="100000"),
            AuditXai(),  # type: ignore[arg-type]
        )
        self.assertTrue(audit.ok)
        self.assertEqual(audit.requisitos_tecnicos, "SSD NVMe")
        self.assertEqual(audit.prazos_entrega, "30 dias")
        self.assertEqual(audit.riscos, "Penalidade por atraso")
        self.assertEqual(audit.market_estimate, Decimal("80000"))
        self.assertEqual(audit.estimated_margin_pct, Decimal("20.00"))
        self.assertEqual(audit.completion_id, "aud-1")

    def test_compute_margin_and_parse_fallback(self) -> None:
        self.assertEqual(
            compute_margin_pct(Decimal("100"), Decimal("75")),
            Decimal("25.00"),
        )
        self.assertIsNone(compute_margin_pct(None, Decimal("10")))
        notice = _notice("Z", "item", value="50")
        fallback = parse_audit_response("texto livre sem json", notice=notice)
        self.assertEqual(fallback.riscos, "texto livre sem json")
        self.assertIn("não estruturado", fallback.requisitos_tecnicos)

    def test_orchestrator_dispatches_consolidated_report(self) -> None:
        from src.modules.bidding.pncp_client import BiddingScan

        xai = _Xai()
        slack = _Slack()
        pncp = _Pncp(
            BiddingScan(
                items=[_notice("PNCP-9", "Fornecimento de notebook")],
                pages_read=1,
            )
        )
        start = date.today().strftime("%Y%m%d")
        end = (date.today() + timedelta(days=30)).strftime("%Y%m%d")
        outcome = Orchestrator(xai_client=xai, slack=slack).dispatch_bidding_report(
            start,
            end,
            pncp_client=pncp,
        )
        self.assertTrue(outcome.ok)
        self.assertTrue(outcome.notified)
        self.assertIn("PNCP-9", outcome.text)
        self.assertTrue(
            "Viabilidade alta" in outcome.text or "Estimativa de catálogo" in outcome.text
        )
        self.assertEqual(slack.errors, [])
        title, message, level = slack.statuses[0]
        self.assertEqual(title, "Licitações PNCP")
        self.assertEqual(level, SlackLevel.SUCCESS)
        self.assertIn("PNCP-9", message)
        self.assertEqual(pncp.calls, [(start, end, 10, "", "")])

    def test_orchestrator_reports_connection_failure(self) -> None:
        class Broken:
            def consultar_periodo(self, *args, **kwargs):
                raise PncpConnectionError("Falha de conexão com o servidor público do PNCP.")

        slack = _Slack()
        outcome = Orchestrator(xai_client=_Xai(), slack=slack).dispatch_bidding_report(
            "20261001",
            "20261022",
            pncp_client=Broken(),
        )
        self.assertFalse(outcome.ok)
        self.assertEqual(len(slack.errors), 1)
        self.assertIn("conexão", slack.errors[0][1])

    def test_orchestrator_skips_grok_when_nothing_matches(self) -> None:
        from src.modules.bidding.pncp_client import BiddingScan

        xai = _Xai()
        slack = _Slack()
        pncp = _Pncp(BiddingScan(items=[_notice("x", "Cadeiras")], pages_read=1))
        outcome = Orchestrator(xai_client=xai, slack=slack).dispatch_bidding_report(
            "20261001",
            "20261022",
            pncp_client=pncp,
        )
        self.assertTrue(outcome.ok)
        self.assertEqual(xai.prompts, [])
        self.assertEqual(slack.statuses[0][2], SlackLevel.WARNING)
        self.assertIn("Nenhuma contratação ativa", outcome.text)


class AutoScannerTests(unittest.TestCase):
    def test_margin_exceeds_threshold_strict(self) -> None:
        from src.modules.bidding.auto_scanner import margin_exceeds_threshold

        self.assertFalse(margin_exceeds_threshold(Decimal("20.00")))
        self.assertTrue(margin_exceeds_threshold(Decimal("20.01")))
        self.assertFalse(margin_exceeds_threshold(None))

    def test_scan_alerts_only_above_20_pct(self) -> None:
        from src.modules.bidding.auto_scanner import scan_and_alert
        from src.modules.bidding.pncp_client import BiddingScan
        from src.modules.bidding.slack_notifier import SlackDispatchResult

        high = _notice(
            "SCAN-HIGH",
            "Aquisição de 10 notebooks",
            value="60000.00",
        )  # custo 45000 → margem 25%
        mid = _notice(
            "SCAN-MID",
            "Aquisição de 10 notebooks",
            value="52000.00",
        )  # ~13.46% — abaixo do limiar estrito >20%
        low = _notice(
            "SCAN-LOW",
            "Aquisição de 10 notebooks",
            value="47000.00",
        )  # ~4%

        class ScannerPncp:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def buscar_periodo(self, q: str = "", **_kwargs):
                self.calls.append(q)
                return BiddingScan(items=[high, mid, low], pages_read=1, truncated=False)

        posted: list[str] = []

        def fake_dispatch(notice, **_kwargs):
            posted.append(notice.control_number)
            return SlackDispatchResult(
                ok=True,
                notified=True,
                control_number=notice.control_number,
            )

        client = ScannerPncp()
        report = scan_and_alert(
            keywords=["notebook"],
            pncp_client=client,  # type: ignore[arg-type]
            dispatcher=fake_dispatch,
            max_pages=1,
        )
        self.assertEqual(client.calls, ["notebook"])
        self.assertEqual(report.evaluated, 3)
        # Margem de catálogo (mesmo 25%) não dispara Slack.
        self.assertEqual(len(report.hits), 0)
        self.assertEqual(posted, [])
        self.assertEqual(report.alerted, 0)

    def test_scan_dry_run_skips_dispatch(self) -> None:
        from src.modules.bidding.auto_scanner import scan_and_alert
        from src.modules.bidding.pncp_client import BiddingScan

        high = _notice(
            "SCAN-DRY",
            "Aquisição de 10 notebooks",
            value="60000.00",
        )

        class ScannerPncp:
            def buscar_periodo(self, q: str = "", **_kwargs):
                return BiddingScan(items=[high], pages_read=1)

        called = {"n": 0}

        def boom(*_a, **_k):
            called["n"] += 1
            raise AssertionError("dispatcher não deve ser chamado em dry-run")

        report = scan_and_alert(
            keywords=["notebook"],
            pncp_client=ScannerPncp(),  # type: ignore[arg-type]
            dispatcher=boom,
            dry_run=True,
        )
        self.assertEqual(len(report.hits), 0)
        self.assertEqual(called["n"], 0)


class PncpOfficialItemsTests(unittest.TestCase):
    """Itens oficiais PNCP — PMMG 1135/2026 (7 linhas) via fixture HTTP."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads(PMMG_FIXTURE.read_text(encoding="utf-8"))
        assert isinstance(cls.fixture, list)
        assert len(cls.fixture) == 7

    def test_parse_control_number_pmmg_1135(self) -> None:
        parts = parse_control_number(PMMG_CONTROL)
        self.assertIsNotNone(parts)
        assert parts is not None
        self.assertEqual(parts.cnpj, "16695025000197")
        self.assertEqual(parts.ano, 2026)
        self.assertEqual(parts.sequencial, 1135)
        self.assertEqual(parts.modality, 1)
        self.assertEqual(
            edital_public_url_for_control(PMMG_CONTROL),
            "https://pncp.gov.br/app/editais/16695025000197/2026/1135",
        )

    def test_parse_lot_items_fixture_has_seven_expected_labels(self) -> None:
        items = parse_lot_items(self.fixture)
        self.assertEqual(len(items), 7)
        labels = [item.short_label for item in items]
        self.assertEqual(
            labels,
            [
                "Bolsa",
                "Câmera",
                "Lente 50mm",
                "Leitor",
                "Cartão 128GB",
                "Bateria",
                "Microfone",
            ],
        )
        # Cartão: qty 3, unitário órgão, total linha
        card = items[4]
        self.assertEqual(card.quantity, Decimal("3"))
        self.assertEqual(card.unit_estimate, Decimal("314.1864"))
        self.assertEqual(card.line_total, Decimal("942.55"))
        self.assertIn("128", card.description)
        self.assertIn("170MB", card.description.upper().replace(" ", ""))

    def test_consultar_itens_mocked_http_fixture(self) -> None:
        expected_url = ITENS_URL_TEMPLATE.format(
            cnpj="16695025000197",
            ano=2026,
            sequencial=1135,
        )

        def handler(params, url=None):
            self.assertIn("/orgaos/16695025000197/compras/2026/1135/itens", url or "")
            return _Response(200, self.fixture)

        session = _Session(handler)
        client = PncpClient(session=session, use_cache=False, max_retries=0)  # type: ignore[arg-type]
        items = client.consultar_itens(PMMG_CONTROL)
        self.assertEqual(len(items), 7)
        self.assertEqual(session.calls[0]["url"], expected_url)
        self.assertEqual(
            [short_item_label(i.description) for i in items],
            ["Bolsa", "Câmera", "Lente 50mm", "Leitor", "Cartão 128GB", "Bateria", "Microfone"],
        )

    def test_official_items_arbitrage_per_item_not_lot_vs_sku(self) -> None:
        items = parse_lot_items(self.fixture)
        edital_total = sum(
            (i.line_total for i in items if i.line_total is not None),
            Decimal("0"),
        )
        notice = BiddingNotice(
            control_number=PMMG_CONTROL,
            object_text="Aquisição de equipamentos fotográficos — PMMG 1135/2026",
            estimated_value=edital_total,
            agency_name="PMMG",
            uf="MG",
            source_url=edital_public_url_for_control(PMMG_CONTROL),
        )
        result = evaluate_lot_arbitrage(notice, official_items=items)
        self.assertEqual(len(result.line_items), 7)
        # Cada linha carrega qty + unitário órgão + total.
        for line, official in zip(result.line_items, items, strict=True):
            self.assertEqual(Decimal(line.quantity), official.quantity)
            self.assertEqual(line.estimated_unit_value, official.unit_estimate)
            self.assertEqual(line.estimated_line_value, official.line_total)
            self.assertIsNotNone(line.market_line_cost)
            # Query específica do produto — 1 oferta ampliada, sem B2C hardcode.
            self.assertTrue(line.query_string)
            self.assertLessEqual(len(line.sources), 1)
            for src in line.sources:
                self.assertFalse(is_category_url(src.url))
                url = src.url.casefold()
                self.assertTrue(
                    "tbm=shop" in url
                    or "google.com/search" in url
                    or "shopping" in url
                )
                self.assertNotIn("kabum.com.br", url)
                self.assertNotIn("mercadolivre", url)
        # Cartão: busca por descrição exata (128GB + velocidade).
        card_line = result.line_items[4]
        self.assertIn("128", card_line.query_string)
        q = product_search_query(items[4].description)
        self.assertIn("Cartão", q)
        self.assertIn("128GB", q)

        # Margem lote = ((Valor Total Edital − Custo Total) / Valor Total) × 100
        assert result.estimated_acquisition_cost is not None
        expected_margin = compute_item_margin_pct(
            edital_total, result.estimated_acquisition_cost
        )
        self.assertEqual(result.estimated_gross_margin_pct, expected_margin)
        # Nunca lote vs um único SKU (ex. só o cartão).
        card_only = result.line_items[4].market_line_cost
        assert card_only is not None
        inflated = compute_item_margin_pct(edital_total, card_only)
        self.assertNotEqual(result.estimated_gross_margin_pct, inflated)
        self.assertLess(result.estimated_gross_margin_pct or Decimal("0"), inflated)

        panel = build_arbitration_panel(notice, official_items=items)
        payload = panel_to_dict(panel)
        self.assertEqual(len(payload["line_items"]), 7)
        self.assertEqual(
            notice.source_url,
            "https://pncp.gov.br/app/editais/16695025000197/2026/1135",
        )
        # Painel expõe unitário/total do órgão (BRL com 2 casas).
        self.assertEqual(payload["line_items"][0]["organ_unit_estimate"], "199.92")
        self.assertEqual(payload["line_items"][0]["organ_line_total"], "199.92")

    def test_isolate_official_items_matches_fixture_count(self) -> None:
        items = parse_lot_items(self.fixture)
        lines = isolate_official_items(items)
        self.assertEqual(len(lines), 7)
        keys = " ".join(line.product_key for line in lines)
        self.assertIn("bolsa", keys)
        self.assertIn("camera", keys)
        self.assertIn("cartao", keys)

    def test_official_description_is_exact_pncp_descricao_not_product_key(self) -> None:
        """UI display name must be character-faithful PNCP descricao."""
        items = parse_lot_items(self.fixture)
        lines = isolate_official_items(items)
        self.assertEqual(len(lines), 7)
        for line, official in zip(lines, items, strict=True):
            self.assertEqual(line.official_description, official.description)
            # product_key is a short fold key — must NOT be the display name.
            self.assertNotEqual(line.official_description.casefold(), line.product_key)
            self.assertGreater(len(line.official_description), len(line.product_key))
        # Explicit PMMG labels: never show just "bolsa" / "camera".
        self.assertTrue(lines[0].official_description.startswith("BOLSA EQUIP"))
        self.assertTrue(lines[1].official_description.startswith("CAMERA FOTOGRAFICA"))
        self.assertIn("128 GB", lines[4].official_description)

        notice = BiddingNotice(
            control_number=PMMG_CONTROL,
            object_text="PMMG foto",
            estimated_value=sum(
                (i.line_total for i in items if i.line_total is not None),
                Decimal("0"),
            ),
            agency_name="PMMG",
            uf="MG",
        )
        payload = panel_to_dict(build_arbitration_panel(notice, official_items=items))
        for row, official in zip(payload["line_items"], items, strict=True):
            self.assertEqual(row["official_description"], official.description)
            self.assertNotEqual(
                row["official_description"].casefold(),
                row["product_key"],
            )

    def test_proportional_fallback_never_leaves_cost_or_margin_empty(self) -> None:
        """Itens sem cotação de catálogo usam 70% do valor → margem ~30%."""
        items = [
            PncpLotItem(
                item_number=1,
                description=(
                    "MATERIAL ESPECIAL BOMBEIROS - TIPO: "
                    "SUPORTE ARTICULADO PARA TABLET USO OPERACIONAL"
                ),
                quantity=Decimal("50"),
                unit_estimate=Decimal("89.90"),
                line_total=Decimal("4495.00"),
                short_label="Suporte",
            ),
            PncpLotItem(
                item_number=2,
                description=(
                    "ACESSORIO OPERACIONAL - TIPO: "
                    "MALETA TERMICA TRANSPORTE AMOSTRAS"
                ),
                quantity=Decimal("30"),
                unit_estimate=Decimal("249.00"),
                line_total=Decimal("7470.00"),
                short_label="Maleta",
            ),
            PncpLotItem(
                item_number=3,
                description=(
                    "FERRAMENTA ESPECIAL - TIPO: "
                    "ALICATE CRIMPADOR CONECTOR RJ45 PROFISSIONAL"
                ),
                quantity=Decimal("10"),
                unit_estimate=Decimal("399.00"),
                line_total=Decimal("3990.00"),
                short_label="Alicate",
            ),
        ]
        edital_total = sum(
            (i.line_total for i in items if i.line_total is not None),
            Decimal("0"),
        )
        notice = BiddingNotice(
            control_number="00161847000158-1-000099/2026",
            object_text="Aquisição de materiais operacionais — Corpo de Bombeiros",
            estimated_value=edital_total,
            agency_name="CBMMG",
            uf="MG",
        )
        result = evaluate_lot_arbitrage(notice, official_items=items)
        self.assertEqual(len(result.line_items), 3)
        for line, official in zip(result.line_items, items, strict=True):
            self.assertIsNotNone(line.market_line_cost)
            self.assertIsNotNone(line.margin_pct)
            assert line.market_line_cost is not None
            assert official.line_total is not None
            expected_cost = (official.line_total * PROPORTIONAL_COST_RATIO).quantize(
                Decimal("0.01")
            )
            # Sem match de catálogo → proporcional; se houver match raro, margem ainda preenchida.
            if line.cost_basis == "proportional":
                self.assertEqual(line.market_line_cost, expected_cost)
                self.assertAlmostEqual(float(line.margin_pct or 0), 30.0, places=1)
                self.assertIn(PROPORTIONAL_COST_LABEL, line.note)
        self.assertIsNotNone(result.estimated_acquisition_cost)
        self.assertIsNotNone(result.estimated_gross_margin_pct)
        self.assertTrue(result.has_proportional_estimates)
        self.assertIn(PROPORTIONAL_COST_LABEL, result.note)

        payload = panel_to_dict(build_arbitration_panel(notice, official_items=items))
        self.assertIsNotNone(payload["estimated_acquisition_cost"])
        self.assertIsNotNone(payload["estimated_gross_margin_pct"])
        self.assertTrue(payload["has_proportional_estimates"])
        for row in payload["line_items"]:
            self.assertIsNotNone(row["line_total"])
            self.assertIsNotNone(row["margin_pct"])

    def test_skip_market_quotes_marks_pending_and_uses_proportional(self) -> None:
        items = [
            PncpLotItem(
                item_number=1,
                description="SSD 500GB NVMe M.2",
                quantity=Decimal("2"),
                unit_estimate=Decimal("400.00"),
                line_total=Decimal("800.00"),
            )
        ]
        notice = BiddingNotice(
            control_number="SIM-SKIP-QUOTES",
            object_text="2 SSD",
            estimated_value=Decimal("800.00"),
        )
        fast = evaluate_lot_arbitrage(
            notice, official_items=items, skip_market_quotes=True
        )
        self.assertTrue(fast.quotes_pending)
        self.assertEqual(fast.line_items[0].cost_basis, "proportional")
        self.assertEqual(fast.line_items[0].market_line_cost, Decimal("560.00"))
        self.assertEqual(fast.estimated_gross_margin_pct, Decimal("30.00"))

        full = evaluate_lot_arbitrage(
            notice, official_items=items, skip_market_quotes=False
        )
        self.assertFalse(full.quotes_pending)
        # SSD está no catálogo — base de mercado real, não proporcional.
        self.assertEqual(full.line_items[0].cost_basis, "market")

    def test_proportional_market_cost_helper(self) -> None:
        unit, line = proportional_market_cost(
            estimated_unit_value=Decimal("100.00"),
            estimated_line_value=Decimal("500.00"),
            quantity=Decimal("5"),
        )
        self.assertEqual(line, Decimal("350.00"))
        self.assertEqual(unit, Decimal("70.00"))
        unit2, line2 = proportional_market_cost(
            estimated_unit_value=Decimal("100.00"),
            estimated_line_value=None,
            quantity=Decimal("0"),
        )
        self.assertEqual(unit2, Decimal("70.00"))
        self.assertEqual(line2, Decimal("70.00"))


if __name__ == "__main__":
    unittest.main()
