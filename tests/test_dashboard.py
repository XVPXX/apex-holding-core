"""Testes do adapter e do servidor HTTP do dashboard de licitações."""

from __future__ import annotations

import json
import os
import unittest
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from urllib.parse import urlencode

from config.settings import SettingsError
from src.core.dashboard_app import create_handler
from src.modules.bidding.dashboard import (
    DashboardFilters,
    apply_dashboard_filters,
    default_date_window,
    load_dashboard,
    matches_search,
    notice_status,
    parse_dashboard_filters,
    resolve_dashboard_mode,
    serialize_notice,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BiddingNotice,
    BiddingScan,
    PncpConnectionError,
    PncpError,
    PncpRateLimitError,
)
from src.modules.grok_client import GrokCompletion


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BRASILIA)


def _notice(
    control: str,
    objeto: str,
    *,
    value: str | None = "1000.00",
    close_at: str = "2026-10-30T18:00:00",
    open_at: str = "2026-10-01T08:00:00",
    agency: str = "Órgão Teste",
    uf: str = "SP",
) -> BiddingNotice:
    return BiddingNotice(
        control_number=control,
        object_text=objeto,
        estimated_value=Decimal(value) if value is not None else None,
        proposal_open_at=_at(open_at),
        proposal_close_at=_at(close_at),
        agency_name=agency,
        uf=uf,
        modality_name="Pregão",
        status_name="Divulgada no PNCP",
    )


class _Pncp:
    def __init__(self, scan: BiddingScan) -> None:
        self.scan = scan
        self.calls: list[tuple] = []
        self.search_calls: list[tuple] = []

    def consultar_periodo(self, data_inicial: str, data_final: str, *, tamanho_pagina: int = 10):
        self.calls.append((data_inicial, data_final, tamanho_pagina))
        return self.scan

    def buscar_periodo(
        self,
        q: str,
        *,
        tamanho_pagina: int = 10,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        **_kwargs,
    ):
        self.search_calls.append((q, data_inicio, data_fim, tamanho_pagina))
        return self.scan


class _BrokenPncp:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def consultar_periodo(self, *args, **kwargs):
        self.calls += 1
        raise self.error

    def buscar_periodo(self, *args, **kwargs):
        self.calls += 1
        raise self.error


class DashboardFilterTests(unittest.TestCase):
    def test_notice_status_and_search(self) -> None:
        active = _notice("A1", "Aquisição de notebooks")
        closed = _notice("C1", "Notebook", close_at="2026-09-01T10:00:00")
        today = datetime(2026, 10, 22).date()
        self.assertEqual(notice_status(active, today=today), "active")
        self.assertEqual(notice_status(closed, today=today), "closed")
        self.assertTrue(matches_search(active, "NOTEBOOK"))
        self.assertTrue(matches_search(active, "órgão"))
        self.assertFalse(matches_search(active, "impressora"))

    def test_apply_filters_status_search_and_it_scope(self) -> None:
        notices = [
            _notice("nb", "Aquisição de notebooks"),
            _notice("old", "Notebook", close_at="2026-09-01T10:00:00"),
            _notice("chair", "Cadeiras de escritório"),
            _notice("sp", "Computadores para escola", agency="Pref. Campinas", uf="SP"),
        ]
        filters = DashboardFilters(
            data_inicial="20261001",
            data_final="20261022",
            search="campinas",
            status="active",
            it_only=True,
        )
        selected = apply_dashboard_filters(
            notices,
            filters,
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual([item.control_number for item in selected], ["sp"])

    def test_parse_filters_rejects_bad_status(self) -> None:
        with self.assertRaises(PncpError):
            parse_dashboard_filters(
                data_inicial="20261001",
                data_final="20261022",
                status="pending",
            )

    def test_serialize_and_load_dashboard(self) -> None:
        notice = _notice("PNCP-1", "Fornecimento de notebook", value="2500.5")
        row = serialize_notice(notice, today=datetime(2026, 10, 22).date())
        self.assertEqual(row.status, "active")
        self.assertEqual(row.estimated_value, "2500.50")

        pncp = _Pncp(BiddingScan(items=[notice, _notice("x", "Cadeiras")], pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(result.scanned, 2)
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "PNCP-1")
        self.assertEqual(pncp.calls, [("20261001", "20261022", 10)])
        self.assertEqual(pncp.search_calls, [])

    def test_load_dashboard_uses_native_search_when_query_present(self) -> None:
        notice = _notice("NB-1", "Aquisição de notebooks para escolas")
        pncp = _Pncp(BiddingScan(items=[notice], pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                search="notebook",
                status="active",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.matched, 1)
        self.assertEqual(pncp.calls, [])
        self.assertEqual(
            pncp.search_calls,
            [("notebook", "20261001", "20261022", 10)],
        )

    def test_default_date_window(self) -> None:
        start, end = default_date_window(today=datetime(2026, 10, 22).date())
        self.assertEqual(end, "20261022")
        self.assertEqual(start, "20261002")

    def test_sim_mode_skips_pncp(self) -> None:
        pncp = _Pncp(BiddingScan(items=[], pages_read=0))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="all",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="sim",
        )
        self.assertEqual(result.source, "sim")
        self.assertEqual(result.mode, "sim")
        self.assertGreaterEqual(result.matched, 1)
        self.assertTrue(all(row.control_number.startswith("SIM-") for row in result.items))
        self.assertEqual(pncp.calls, [])

    def test_auto_fallback_to_sim_on_429(self) -> None:
        broken = _BrokenPncp(PncpRateLimitError("PNCP limitou a taxa", retry_after=2.0))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                it_only=True,
            ),
            pncp_client=broken,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="auto",
        )
        self.assertEqual(result.source, "sim")
        self.assertIsNotNone(result.fallback_reason)
        self.assertIn("limitou", (result.fallback_reason or "").casefold())
        self.assertEqual(broken.calls, 1)

    def test_live_mode_rethrows_without_fallback_flag(self) -> None:
        broken = _BrokenPncp(PncpConnectionError("offline"))
        previous = os.environ.pop("APEX_PNCP_FALLBACK", None)
        try:
            with self.assertRaises(PncpConnectionError):
                load_dashboard(
                    DashboardFilters(
                        data_inicial="20261001",
                        data_final="20261022",
                    ),
                    pncp_client=broken,  # type: ignore[arg-type]
                    mode="live",
                )
        finally:
            if previous is not None:
                os.environ["APEX_PNCP_FALLBACK"] = previous

    def test_resolve_mode_from_env_simulate(self) -> None:
        previous = os.environ.get("APEX_PNCP_SIMULATE")
        mode_prev = os.environ.get("APEX_PNCP_MODE")
        try:
            os.environ.pop("APEX_PNCP_MODE", None)
            os.environ["APEX_PNCP_SIMULATE"] = "1"
            self.assertEqual(resolve_dashboard_mode(), "sim")
        finally:
            if previous is None:
                os.environ.pop("APEX_PNCP_SIMULATE", None)
            else:
                os.environ["APEX_PNCP_SIMULATE"] = previous
            if mode_prev is None:
                os.environ.pop("APEX_PNCP_MODE", None)
            else:
                os.environ["APEX_PNCP_MODE"] = mode_prev


class _FakeSocket:
    def makefile(self, *_args, **_kwargs):
        return BytesIO()


class _AuditGrok:
    def complete(self, prompt, *, system=None, max_completion_tokens=256):
        return GrokCompletion(
            id="cmp-audit",
            model="grok-4.7",
            text=(
                '{"requisitos_tecnicos":"Intel i5",'
                '"prazos_entrega":"45 dias",'
                '"riscos":"Garantia curta",'
                '"market_estimate_brl":70000,'
                '"margin_note":"margem confortável"}'
            ),
            raw={"id": "cmp-audit"},
        )


class DashboardHttpTests(unittest.TestCase):
    def _request(
        self,
        path: str,
        pncp: _Pncp | None = None,
        *,
        method: str = "GET",
        body: dict | None = None,
        grok_factory=None,
    ) -> tuple[int, dict]:
        handler_cls = create_handler(pncp, grok_factory=grok_factory)  # type: ignore[arg-type]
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
        headers: list[tuple[str, str]] = []

        def send_response(code, message=None):  # noqa: ARG001
            status_holder["code"] = code

        def send_header(keyword, value):
            headers.append((keyword, value))

        def end_headers():
            return None

        handler.send_response = send_response  # type: ignore[method-assign]
        handler.send_header = send_header  # type: ignore[method-assign]
        handler.end_headers = end_headers  # type: ignore[method-assign]
        if method == "POST":
            handler.do_POST()
        else:
            handler.do_GET()
        raw = handler.wfile.getvalue().decode("utf-8")
        return status_holder["code"], json.loads(raw)

    def test_health_endpoint(self) -> None:
        status, payload = self._request("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertIn("pncp_mode", payload)

    def test_bids_endpoint_sim_mode_query(self) -> None:
        status, payload = self._request(
            "/api/bids?data_inicial=20261001&data_final=20261022&mode=sim&status=active"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "sim")
        self.assertEqual(payload["mode"], "sim")
        self.assertGreaterEqual(payload["matched"], 1)

    def test_bids_endpoint_uses_native_search(self) -> None:
        pncp = _Pncp(
            BiddingScan(
                items=[
                    _notice("PNCP-9", "Fornecimento de notebook"),
                    _notice("Z", "Cadeiras"),
                ],
                pages_read=1,
            )
        )
        query = urlencode(
            {
                "data_inicial": "20261001",
                "data_final": "20261022",
                "status": "active",
                "search": "notebook",
                "it_only": "1",
            }
        )
        status, payload = self._request(f"/api/bids?{query}", pncp=pncp)
        self.assertEqual(status, 200)
        self.assertEqual(payload["matched"], 1)
        self.assertEqual(payload["items"][0]["control_number"], "PNCP-9")
        self.assertEqual(pncp.calls, [])
        self.assertEqual(
            pncp.search_calls,
            [("notebook", "20261001", "20261022", 10)],
        )

    def test_bids_endpoint_rejects_bad_status(self) -> None:
        status, payload = self._request(
            "/api/bids?data_inicial=20261001&data_final=20261022&status=weird"
        )
        self.assertEqual(status, 400)
        self.assertIn("status", payload["error"])

    def test_audit_endpoint_returns_structured_margin(self) -> None:
        status, payload = self._request(
            "/api/audit",
            method="POST",
            body={
                "control_number": "PNCP-9",
                "object_text": "Fornecimento de notebook",
                "estimated_value": "100000",
                "agency_name": "Órgão",
                "uf": "SP",
            },
            grok_factory=lambda: _AuditGrok(),
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["requisitos_tecnicos"], "Intel i5")
        self.assertEqual(payload["estimated_margin_pct"], "30.00")
        self.assertEqual(payload["completion_id"], "cmp-audit")

    def test_audit_endpoint_degrades_without_api_key(self) -> None:
        def boom():
            raise SettingsError("XAI_API_KEY não está definida no ambiente.")

        status, payload = self._request(
            "/api/audit",
            method="POST",
            body={"control_number": "PNCP-9", "object_text": "notebook"},
            grok_factory=boom,
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertIn("XAI_API_KEY", payload["error"])


if __name__ == "__main__":
    unittest.main()
