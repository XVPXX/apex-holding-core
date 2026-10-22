"""Testes unitários do módulo de licitações. Não chama PNCP, x.ai nem Slack."""

from __future__ import annotations

import unittest
from datetime import datetime
from decimal import Decimal

import requests

from src.modules.bidding.analyzer import analyze_opportunities
from src.modules.bidding.filters import filter_it_opportunities, select_best_opportunities
from src.modules.bidding.pncp_client import (
    BRASILIA,
    PROPOSTA_URL,
    BiddingNotice,
    PncpClient,
    PncpConnectionError,
    PncpError,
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
    close_at: str = "2026-10-30T18:00:00",
    open_at: str = "2026-10-01T08:00:00",
) -> BiddingNotice:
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
    def __init__(self, status_code: int, payload: dict | None = None, *, invalid_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._invalid_json = invalid_json
        self.content = b"" if payload is None and status_code == 204 else b"{}"

    def json(self) -> dict:
        if self._invalid_json:
            raise ValueError("invalid")
        return self._payload or {}


class _Session:
    def __init__(self, handler):
        self.calls: list[dict] = []
        self._handler = handler

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append(
            {"url": url, "params": params, "timeout": timeout, "headers": headers}
        )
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

    def consultar_periodo(self, data_inicial: str, data_final: str, *, tamanho_pagina: int = 10):
        self.calls.append((data_inicial, data_final, tamanho_pagina))
        return self.scan


class PncpClientTests(unittest.TestCase):
    def test_sends_dates_and_pagination(self) -> None:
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
        page = PncpClient(session).consultar_propostas(
            "20261001",
            "20261022",
            pagina=2,
            tamanho_pagina=10,
            codigo_modalidade=8,
        )

        self.assertEqual(session.calls[0]["url"], PROPOSTA_URL)
        self.assertEqual(
            session.calls[0]["params"],
            {
                "dataInicial": "20261001",
                "dataFinal": "20261022",
                "pagina": 2,
                "tamanhoPagina": 10,
                "codigoModalidadeContratacao": 8,
            },
        )
        self.assertEqual(page.items[0].control_number, "123")
        self.assertEqual(page.items[0].estimated_value, Decimal("10.5"))
        self.assertEqual(page.items[0].uf, "RJ")

    def test_rejects_invalid_dates_before_request(self) -> None:
        session = _Session(lambda params: _Response(200, {"data": []}))
        client = PncpClient(session)
        with self.assertRaises(PncpError):
            client.consultar_propostas("2026-10-01", "20261022")
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261340", "20261022")
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261022", "20261001")
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261001", "20261022", pagina=0)
        with self.assertRaises(PncpError):
            client.consultar_propostas("20261001", "20261022", tamanho_pagina=51)
        self.assertEqual(session.calls, [])

    def test_connection_failure(self) -> None:
        class Down:
            def get(self, *args, **kwargs):
                raise requests.ConnectionError("offline")

        with self.assertRaises(PncpConnectionError):
            PncpClient(Down()).consultar_propostas("20261001", "20261022")

    def test_http_error_and_empty_page(self) -> None:
        denied = _Session(lambda params: _Response(500, {"message": "erro"}))
        with self.assertRaises(PncpError) as caught:
            PncpClient(denied).consultar_propostas("20261001", "20261022")
        self.assertEqual(caught.exception.status_code, 500)

        empty = _Session(lambda params: _Response(204))
        page = PncpClient(empty).consultar_propostas("20261001", "20261022")
        self.assertEqual(page.items, [])
        self.assertTrue(page.empty)

    def test_walks_pages_and_marks_truncation(self) -> None:
        def handler(params):
            page = params["pagina"]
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

        scan = PncpClient(_Session(handler), max_pages=2).consultar_periodo(
            "20261001",
            "20261022",
            tamanho_pagina=10,
        )
        self.assertEqual([item.control_number for item in scan.items], ["1", "2"])
        self.assertTrue(scan.truncated)
        self.assertEqual(scan.pages_read, 2)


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


class FlowTests(unittest.TestCase):
    def test_analyzer_sends_opportunities_to_xai(self) -> None:
        client = _Xai()
        analysis = analyze_opportunities([_notice("PNCP-9", "Fornecimento de notebook")], client)
        self.assertIn("PNCP-9", client.prompts[0])
        self.assertIn("viabilidade", client.prompts[0].casefold())
        self.assertIn("margem", client.prompts[0].casefold())
        self.assertGreater(client.tokens[0], 256)
        self.assertIn("Viabilidade alta", analysis.text)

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
        outcome = Orchestrator(xai_client=xai, slack=slack).dispatch_bidding_report(
            "20261001",
            "20261022",
            pncp_client=pncp,
        )
        self.assertTrue(outcome.ok)
        self.assertTrue(outcome.notified)
        self.assertIn("PNCP-9", outcome.text)
        self.assertIn("Viabilidade alta", outcome.text)
        self.assertEqual(slack.errors, [])
        title, message, level = slack.statuses[0]
        self.assertEqual(title, "Licitações PNCP")
        self.assertEqual(level, SlackLevel.SUCCESS)
        self.assertIn("PNCP-9", message)
        self.assertEqual(pncp.calls, [("20261001", "20261022", 10)])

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


if __name__ == "__main__":
    unittest.main()
