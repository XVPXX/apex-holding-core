"""Copiloto Tático — parse de link/ID PNCP e pipeline de análise."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from io import BytesIO

from src.core.dashboard_app import create_handler
from src.modules.bidding.dashboard import clear_notice_index
from src.modules.bidding.summary import clear_summary_cache
from src.modules.bidding.dashboard import (
    decode_control_path_segment,
    detail_path_for,
    encode_control_path_segment,
)
from src.modules.bidding.edital_copilot import (
    fetch_notice_for_copilot,
    normalize_pncp_input,
    process_edital_analysis,
    resolve_control_from_input,
)
from src.modules.bidding.pncp_client import (
    PncpClient,
    PncpConnectionError,
    PncpError,
    parse_control_number,
    parse_pncp_reference,
)
from src.modules.grok_client import GrokCompletion


CONTROL = "00161847000158-1-000005/2026"


class _Response:
    def __init__(self, status: int, payload):
        self.status_code = status
        self._payload = payload
        self.headers: dict[str, str] = {}
        self.content = (
            payload.encode("utf-8")
            if isinstance(payload, str)
            else json.dumps(payload).encode("utf-8")
        )

    def json(self):
        if isinstance(self._payload, str):
            return json.loads(self._payload)
        return self._payload


class _Session:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append({"url": url, "params": params or {}})
        return self._handler(params or {}, url=url)


class _AuditGrok:
    def complete(self, prompt, *, system=None, max_completion_tokens=256):
        return GrokCompletion(
            id="cmp-copilot",
            model="grok-test",
            text=(
                '{"requisitos_tecnicos":"Certificação ISO",'
                '"prazos_entrega":"30 dias",'
                '"riscos":"Multa por atraso",'
                '"condicoes_pagamento":"30 dias após empenho",'
                '"local_execucao":"Belo Horizonte/MG",'
                '"market_estimate_brl":80000,'
                '"price_suggestion_brl":95000,'
                '"viability":"alta",'
                '"margin_note":"ok"}'
            ),
            raw={"id": "cmp-copilot"},
        )


class _FakeSocket:
    def makefile(self, *_args, **_kwargs):
        return BytesIO()


def _compra_payload() -> dict:
    return {
        "numeroControlePNCP": CONTROL,
        "objetoCompra": "Aquisição de notebooks e monitores",
        "informacaoComplementar": "Entrega em BH",
        "valorTotalEstimado": 100000,
        "dataAberturaProposta": "2026-10-01T09:00:00",
        "dataEncerramentoProposta": "2026-10-30T18:00:00",
        "situacaoCompraNome": "Recebendo proposta",
        "modalidadeNome": "Pregão - Eletrônico",
        "orgaoEntidade": {"razaoSocial": "PREFEITURA TESTE"},
        "unidadeOrgao": {
            "ufSigla": "MG",
            "municipioNome": "Belo Horizonte",
        },
    }


def _pncp_client() -> PncpClient:
    compra = _compra_payload()

    def handler(params, url=None):
        u = url or ""
        if u.endswith("/arquivos"):
            return _Response(
                200,
                [
                    {
                        "titulo": "Edital PDF",
                        "tipoDocumentoNome": "Edital",
                        "sequencialDocumento": 1,
                    }
                ],
            )
        if u.endswith("/itens"):
            return _Response(200, [])
        # Cadastro vivo: /api/consulta/v1/orgaos/.../compras/...
        if "/compras/2026/5" in u and "/itens" not in u and "/arquivos" not in u:
            return _Response(200, compra)
        return _Response(404, {"error": "missing"})

    return PncpClient(
        session=_Session(handler),  # type: ignore[arg-type]
        use_cache=False,
        max_retries=0,
    )


class ParsePncpReferenceTests(unittest.TestCase):
    def test_control_number(self) -> None:
        parts = parse_pncp_reference(CONTROL)
        assert parts is not None
        self.assertEqual(parts.cnpj, "00161847000158")
        self.assertEqual(parts.ano, 2026)
        self.assertEqual(parts.sequencial, 5)
        self.assertEqual(parts.modality, 1)

    def test_edital_url(self) -> None:
        url = "https://pncp.gov.br/app/editais/00161847000158/2026/5"
        parts = parse_pncp_reference(url)
        assert parts is not None
        self.assertEqual(parts.cnpj, "00161847000158")
        self.assertEqual(parts.ano, 2026)
        self.assertEqual(parts.sequencial, 5)
        self.assertIsNone(parts.modality)

    def test_edital_url_without_app_prefix(self) -> None:
        """Portal público usa /editais/... (sem /app) — caso real do usuário."""
        url = "https://pncp.gov.br/editais/03389126000198/2026/119"
        parts = parse_pncp_reference(url)
        assert parts is not None
        self.assertEqual(parts.cnpj, "03389126000198")
        self.assertEqual(parts.ano, 2026)
        self.assertEqual(parts.sequencial, 119)
        control = "03389126000198-1-000119/2026"
        self.assertEqual(parse_pncp_reference(control), parse_control_number(control))

    def test_resolve_control_from_input(self) -> None:
        self.assertEqual(resolve_control_from_input(f"  {CONTROL}  "), CONTROL)
        with self.assertRaises(PncpError):
            resolve_control_from_input("xyz")

    def test_normalize_strips_quotes(self) -> None:
        self.assertEqual(normalize_pncp_input(f'"{CONTROL}"'), CONTROL)

    def test_detail_path_avoids_percent_2f(self) -> None:
        path = detail_path_for("03389126000198-1-000119/2026")
        self.assertNotIn("%2F", path)
        self.assertNotIn("%2f", path)
        self.assertIn("@2026", path)
        self.assertEqual(
            decode_control_path_segment(encode_control_path_segment(
                "03389126000198-1-000119/2026"
            )),
            "03389126000198-1-000119/2026",
        )


class CopilotPipelineTests(unittest.TestCase):
    def test_fetch_notice_and_attachments(self) -> None:
        client = _pncp_client()
        notice, attachments, source = fetch_notice_for_copilot(
            "https://pncp.gov.br/app/editais/00161847000158/2026/5",
            pncp_client=client,
        )
        self.assertEqual(notice.control_number, CONTROL)
        self.assertEqual(notice.uf, "MG")
        self.assertEqual(source, "live")
        self.assertEqual(len(attachments), 1)
        self.assertIn("Edital", attachments[0].title)

    def test_process_with_grok(self) -> None:
        result = process_edital_analysis(
            CONTROL,
            pncp_client=_pncp_client(),
            grok_client=_AuditGrok(),  # type: ignore[arg-type]
            run_grok=True,
            db_cache=None,
        )
        self.assertEqual(result.control_number, CONTROL)
        self.assertTrue(result.detail_path.startswith("/bidding/"))
        self.assertTrue(result.grok_ok)
        assert result.audit is not None
        self.assertEqual(result.audit.condicoes_pagamento, "30 dias após empenho")
        self.assertEqual(result.audit.local_execucao, "Belo Horizonte/MG")
        self.assertIn("arbitration", result.to_api_dict())

    def test_compra_uses_consulta_api_not_legacy_pncp(self) -> None:
        """Cadastro da compra migrou para /api/consulta/v1/orgaos/..."""
        calls: list[str] = []

        def handler(params, url=None):
            u = url or ""
            calls.append(u)
            if "/api/consulta/v1/orgaos/" in u and u.rstrip("/").endswith("/5"):
                return _Response(200, _compra_payload())
            if "/api/pncp/v1/orgaos/" in u and "/compras/" in u and not u.endswith(("/itens", "/arquivos")):
                return _Response(
                    301,
                    {
                        "status": "301",
                        "message": (
                            "Este endpoint foi movido para: "
                            "https://pncp.gov.br/api/consulta/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}"
                        ),
                    },
                )
            if u.endswith("/itens") or u.endswith("/arquivos"):
                return _Response(200, [])
            return _Response(404, {})

        client = PncpClient(
            session=_Session(handler),  # type: ignore[arg-type]
            use_cache=False,
            max_retries=0,
        )
        notice = client.consultar_compra(CONTROL)
        self.assertEqual(notice.control_number, CONTROL)
        self.assertTrue(any("/api/consulta/v1/orgaos/" in u for u in calls))

    def test_fallback_to_search_when_compra_fails(self) -> None:
        """API de compra instável → resolve via /api/search (caso 03389126…)."""
        control = "03389126000198-1-000119/2026"
        search_hit = {
            "numero_controle_pncp": control,
            "description": "PERIFÉRICOS DE INFORMÁTICA PARA O 3º COB",
            "title": "Aviso de Contratação Direta nº 26/2026",
            "item_url": "/compras/03389126000198/2026/119",
            "orgao_nome": "COMANDO DA AERONAUTICA",
            "uf": "RJ",
            "municipio_nome": "Rio de Janeiro",
            "modalidade_nome": "Dispensa",
            "situacao_nome": "Divulgada no PNCP",
            "valor_total_estimado": 45000,
        }

        def handler(params, url=None):
            u = url or ""
            if "/api/search" in u:
                return _Response(200, {"items": [search_hit], "total": 1})
            if "/compras/" in u:
                # Simula falha/timeout da API de compra (HTTP 404/5xx).
                return _Response(404, {"error": "Not Found"})
            return _Response(404, {})

        client = PncpClient(
            session=_Session(handler),  # type: ignore[arg-type]
            use_cache=False,
            max_retries=0,
        )
        notice, _attachments, _source = fetch_notice_for_copilot(
            "https://pncp.gov.br/editais/03389126000198/2026/119",
            pncp_client=client,
        )
        self.assertEqual(notice.control_number, control)
        self.assertIn("PERIFÉRICOS", notice.object_text.upper())


class CopilotHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["APEX_SUMMARY_CACHE_DIR"] = self._tmpdir.name
        self._prev_db_disable = os.environ.get("APEX_BIDDING_DB_DISABLE")
        os.environ["APEX_BIDDING_DB_DISABLE"] = "1"

    def tearDown(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir.cleanup()
        os.environ.pop("APEX_SUMMARY_CACHE_DIR", None)
        if self._prev_db_disable is None:
            os.environ.pop("APEX_BIDDING_DB_DISABLE", None)
        else:
            os.environ["APEX_BIDDING_DB_DISABLE"] = self._prev_db_disable

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict | None = None,
        raw: bool = False,
    ) -> tuple[int, dict | str | bytes]:
        handler_cls = create_handler(
            _pncp_client(),
            mode="live",
            grok_factory=lambda: _AuditGrok(),  # type: ignore[arg-type,return-value]
        )
        handler = handler_cls.__new__(handler_cls)
        handler.client_address = ("127.0.0.1", 0)
        handler.request = _FakeSocket()
        handler.server = None
        raw_body = b""
        if body is not None:
            raw_body = json.dumps(body).encode("utf-8")
        handler.headers = {"Content-Length": str(len(raw_body))}  # type: ignore[assignment]
        handler.wfile = BytesIO()
        handler.rfile = BytesIO(raw_body)
        handler.command = method
        handler.path = path
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"{method} {path} HTTP/1.1"
        handler.close_connection = True
        status_holder: dict[str, int] = {}

        def send_response(code, message=None):  # noqa: ARG001
            status_holder["code"] = code

        def send_header(keyword, value):  # noqa: ARG001
            return None

        def end_headers():
            return None

        handler.send_response = send_response  # type: ignore[method-assign]
        handler.send_header = send_header  # type: ignore[method-assign]
        handler.end_headers = end_headers  # type: ignore[method-assign]
        if method == "POST":
            handler.do_POST()
        else:
            handler.do_GET()
        payload = handler.wfile.getvalue()
        if raw:
            return status_holder["code"], payload
        text = payload.decode("utf-8")
        try:
            return status_holder["code"], json.loads(text)
        except json.JSONDecodeError:
            return status_holder["code"], text

    def test_analise_route_serves_dashboard(self) -> None:
        status, html = self._request("/analise", raw=False)
        self.assertEqual(status, 200)
        assert isinstance(html, str)
        self.assertIn("Copiloto Tático de Licitações", html)
        self.assertIn("Processar e Analisar Edital", html)
        self.assertIn("nav-analise", html)
        self.assertIn("Radar de Oportunidades", html)
        self.assertIn("copilot-input", html)

    def test_list_page_also_has_analise_nav(self) -> None:
        status, html = self._request("/", raw=False)
        self.assertEqual(status, 200)
        assert isinstance(html, str)
        self.assertIn('data-view="analise"', html)
        self.assertIn("Análise de Edital", html)

    def test_process_endpoint(self) -> None:
        status, body = self._request(
            "/api/analise/process",
            method="POST",
            body={"input": CONTROL},
        )
        self.assertEqual(status, 200)
        assert isinstance(body, dict)
        self.assertTrue(body["ok"])
        self.assertEqual(body["control_number"], CONTROL)
        self.assertTrue(body["detail_path"].startswith("/bidding/"))
        self.assertTrue(body["grok_ok"])
        self.assertEqual(
            body["audit"]["condicoes_pagamento"], "30 dias após empenho"
        )

    def test_process_rejects_empty(self) -> None:
        status, body = self._request(
            "/api/analise/process",
            method="POST",
            body={"input": ""},
        )
        self.assertEqual(status, 400)
        assert isinstance(body, dict)
        self.assertFalse(body.get("ok", True) and "error" not in body)


if __name__ == "__main__":
    unittest.main()
