"""Testes do cache SQLite, sync worker e countdown / dashboard local-first."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from src.modules.bidding.dashboard import (
    CATEGORY_CHIP_QUERIES,
    DashboardFilters,
    clear_notice_index,
    load_dashboard,
    load_notice_detail,
    serialize_notice,
)
from src.modules.bidding.db_cache import (
    DB_PATH_ENV,
    BiddingDbCache,
    countdown_fields,
    reset_engines,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BiddingNotice,
    BiddingScan,
    PncpConnectionError,
)
from src.modules.bidding.pncp_sync_worker import sync_pncp_to_cache
from src.modules.bidding.summary import clear_summary_cache


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BRASILIA)


def _notice(
    control: str,
    objeto: str = "Aquisição de notebooks Dell",
    *,
    value: str | None = "15000.00",
    close_at: str = "2026-10-30T18:00:00",
    open_at: str = "2026-10-01T08:00:00",
    agency: str = "Prefeitura de Muriaé",
    uf: str = "MG",
) -> BiddingNotice:
    return BiddingNotice(
        control_number=control,
        object_text=objeto,
        estimated_value=Decimal(value) if value is not None else None,
        proposal_open_at=_at(open_at),
        proposal_close_at=_at(close_at),
        agency_name=agency,
        uf=uf,
        modality_name="Pregão Eletrônico",
        status_name="Recebendo proposta",
        municipality="Muriaé",
        source_url="https://pncp.gov.br/app/editais/1",
    )


class CountdownTests(unittest.TestCase):
    def test_countdown_future(self) -> None:
        now = _at("2026-10-23T12:00:00")
        close = now + timedelta(days=1, hours=2, minutes=5)
        fields = countdown_fields(close, now=now)
        self.assertEqual(fields["seconds_remaining"], 86400 + 7200 + 300)
        label = str(fields["countdown_label"])
        self.assertIn("1d", label)
        self.assertIn("2h", label)

    def test_countdown_past(self) -> None:
        now = _at("2026-10-23T12:00:00")
        fields = countdown_fields(now - timedelta(hours=1), now=now)
        self.assertEqual(fields["seconds_remaining"], 0)
        self.assertEqual(fields["countdown_label"], "Encerrado")

    def test_countdown_none(self) -> None:
        fields = countdown_fields(None)
        self.assertIsNone(fields["seconds_remaining"])
        self.assertEqual(fields["countdown_label"], "—")

    def test_serialize_includes_countdown(self) -> None:
        clear_summary_cache()
        row = serialize_notice(
            _notice("C-1"),
            today=datetime(2026, 10, 22).date(),
        )
        self.assertIsNotNone(row.seconds_remaining)
        self.assertTrue(row.countdown_label)
        self.assertNotEqual(row.countdown_label, "—")


class DbCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test.sqlite3"
        reset_engines()
        self.cache = BiddingDbCache(self.db_path)
        self._prev_disable = os.environ.get("APEX_BIDDING_DB_DISABLE")
        os.environ.pop("APEX_BIDDING_DB_DISABLE", None)
        os.environ[DB_PATH_ENV] = str(self.db_path)

    def tearDown(self) -> None:
        reset_engines()
        self._tmpdir.cleanup()
        os.environ.pop(DB_PATH_ENV, None)
        if self._prev_disable is None:
            os.environ.pop("APEX_BIDDING_DB_DISABLE", None)
        else:
            os.environ["APEX_BIDDING_DB_DISABLE"] = self._prev_disable
        clear_notice_index()
        clear_summary_cache()

    def test_upsert_and_get_by_control(self) -> None:
        n1 = _notice("PNCP-001", uf="MG")
        n2 = _notice("PNCP-002", "Serviços de limpeza", uf="SP", value="2000.00")
        self.assertEqual(self.cache.upsert_notices([n1, n2]), 2)
        self.assertEqual(self.cache.count_notices(), 2)
        got = self.cache.get_by_control("PNCP-001")
        assert got is not None
        self.assertEqual(got.agency_name, "Prefeitura de Muriaé")
        self.assertEqual(got.uf, "MG")
        self.assertEqual(got.estimated_value, Decimal("15000.00"))
        self.assertIsNotNone(got.proposal_close_at)
        # Upsert atualiza
        updated = _notice("PNCP-001", "Notebooks atualizados", uf="MG", value="16000.00")
        self.cache.upsert_notices([updated])
        self.assertEqual(self.cache.count_notices(), 2)
        again = self.cache.get_by_control("PNCP-001")
        assert again is not None
        self.assertIn("atualizados", again.object_text)
        self.assertEqual(again.estimated_value, Decimal("16000.00"))

    def test_query_by_uf_and_search(self) -> None:
        self.cache.upsert_notices(
            [
                _notice("A", "Aquisição de SSD", uf="MG"),
                _notice("B", "Obras de pavimentação", uf="MG"),
                _notice("C", "Aquisição de SSD", uf="RJ"),
            ]
        )
        mg = self.cache.query(uf="MG")
        self.assertEqual({n.control_number for n in mg}, {"A", "B"})
        ssd = self.cache.query(search="ssd")
        self.assertEqual({n.control_number for n in ssd}, {"A", "C"})

    def test_sync_worker_upserts_mocked_pncp(self) -> None:
        notices = [
            _notice("S1", "Notebook", uf="MG"),
            _notice("S2", "Impressora", uf="SP"),
        ]
        client = MagicMock()
        client.buscar_periodo.return_value = BiddingScan(
            items=notices, pages_read=1, source="live"
        )
        client.consultar_periodo.return_value = BiddingScan(
            items=[_notice("S3", "Servidor", uf="MG")],
            pages_read=1,
            source="live",
        )
        report = sync_pncp_to_cache(
            keywords=["notebook"],
            ufs=["MG"],
            pncp_client=client,
            db_cache=self.cache,
            max_pages=1,
            use_lock=False,
            max_retries=0,
        )
        self.assertEqual(report.upserted, 3)
        self.assertFalse(report.errors)
        self.assertEqual(self.cache.count_notices(), 3)
        client.buscar_periodo.assert_called()
        client.consultar_periodo.assert_called()

    def test_sync_worker_records_pncp_errors(self) -> None:
        client = MagicMock()
        client.buscar_periodo.side_effect = PncpConnectionError("timeout")
        report = sync_pncp_to_cache(
            keywords=["notebook"],
            ufs=(),
            pncp_client=client,
            db_cache=self.cache,
            use_lock=False,
            max_retries=0,
        )
        self.assertTrue(report.errors)
        self.assertEqual(report.upserted, 0)

    def test_load_dashboard_serves_sqlite_without_network(self) -> None:
        self.cache.upsert_notices(
            [
                _notice("L1", "Aquisição de notebooks", uf="MG"),
                _notice("L2", "Aquisição de notebooks", uf="SP"),
            ]
        )

        class _FailPncp:
            def buscar_periodo(self, *args, **kwargs):  # noqa: ANN002
                raise AssertionError("não deve chamar PNCP com cache hit")

            def consultar_periodo(self, *args, **kwargs):  # noqa: ANN002
                raise AssertionError("não deve chamar PNCP com cache hit")

        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                status="active",
                uf="MG",
                search="",
            ),
            pncp_client=_FailPncp(),  # type: ignore[arg-type]
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "sqlite")
        self.assertFalse(result.live_fetch)
        self.assertFalse(result.hydrated_from_live)
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "L1")
        self.assertIsNotNone(result.items[0].seconds_remaining)
        self.assertTrue(result.items[0].countdown_label)

    def test_load_dashboard_empty_cache_falls_through_and_populates(self) -> None:
        notices = [_notice("N1", "Aquisição de notebooks", uf="MG")]
        client = MagicMock()
        client.consultar_periodo.return_value = BiddingScan(
            items=notices, pages_read=1, source="live"
        )
        self.assertEqual(self.cache.count_notices(), 0)
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                status="active",
                uf="MG",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "live")
        self.assertTrue(result.live_fetch)
        self.assertTrue(result.hydrated_from_live)
        self.assertGreaterEqual(self.cache.count_notices(), 1)
        self.assertIsNotNone(self.cache.get_by_control("N1"))

    def test_hybrid_term_miss_live_upsert_then_sqlite_hit(self) -> None:
        """SQLite vazio para o termo → live mock → upsert → 2ª chamada só sqlite."""
        # Pool local com avisos irrelevantes (não batem "impressora").
        self.cache.upsert_notices(
            [
                _notice("OTHER-1", "Aquisição de notebooks Dell", uf="MG"),
                _notice("OTHER-2", "Contratação de limpeza", uf="SP"),
            ]
        )
        live_notice = _notice(
            "IMP-1",
            "Aquisição de impressora multifuncional laser",
            uf="MG",
            value="8500.00",
        )
        client = MagicMock()
        client.consultar_periodo.return_value = BiddingScan(
            items=[live_notice], pages_read=1, source="live"
        )

        first = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="impressora",
                status="active",
                uf="",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(first.source, "live")
        self.assertTrue(first.live_fetch)
        self.assertTrue(first.hydrated_from_live)
        self.assertEqual(first.matched, 1)
        self.assertEqual(first.items[0].control_number, "IMP-1")
        client.consultar_periodo.assert_called_once()
        client.buscar_periodo.assert_not_called()
        self.assertIsNotNone(self.cache.get_by_control("IMP-1"))

        class _FailPncp:
            def buscar(self, *args, **kwargs):  # noqa: ANN002
                raise AssertionError("2ª chamada deve servir SQLite sem rede")

            def buscar_periodo(self, *args, **kwargs):  # noqa: ANN002
                raise AssertionError("2ª chamada deve servir SQLite sem rede")

            def consultar_periodo(self, *args, **kwargs):  # noqa: ANN002
                raise AssertionError("2ª chamada deve servir SQLite sem rede")

        second = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="impressora",
                status="active",
                uf="",
            ),
            pncp_client=_FailPncp(),  # type: ignore[arg-type]
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(second.source, "sqlite")
        self.assertFalse(second.live_fetch)
        self.assertFalse(second.hydrated_from_live)
        self.assertEqual(second.matched, 1)
        self.assertEqual(second.items[0].control_number, "IMP-1")

    def test_hybrid_uf_miss_triggers_live_proposta(self) -> None:
        """UF sem hits no SQLite → proposta live + flags de hidratação."""
        self.cache.upsert_notices([_notice("SP-1", "Notebooks", uf="SP")])
        live = [_notice("RJ-1", "Notebooks escolares", uf="RJ")]
        client = MagicMock()
        client.consultar_periodo.return_value = BiddingScan(
            items=live, pages_read=2, source="live"
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="",
                status="active",
                uf="RJ",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "live")
        self.assertTrue(result.live_fetch)
        self.assertTrue(result.hydrated_from_live)
        self.assertEqual(result.items[0].control_number, "RJ-1")
        client.consultar_periodo.assert_called_once()
        self.assertIsNotNone(self.cache.get_by_control("RJ-1"))

    def test_hybrid_live_failure_after_empty_cache_soft_empty(self) -> None:
        """live: proposta + portal falham e cache vazio → 200 soft vazio (sem SIM)."""
        client = MagicMock()
        client.consultar_periodo.side_effect = PncpConnectionError(
            "Falha de conexão com o servidor público do PNCP."
        )
        client.buscar.side_effect = PncpConnectionError("PNCP offline")
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="nobreak",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "sqlite")
        self.assertEqual(result.matched, 0)
        self.assertTrue(result.live_fetch)
        self.assertFalse(result.hydrated_from_live)
        self.assertIsNotNone(result.fallback_reason)
        self.assertIn("API do PNCP indisponível", result.fallback_reason or "")
        client.consultar_periodo.assert_called_once()
        client.buscar.assert_called_once()
        client.buscar_periodo.assert_not_called()

    def test_hybrid_live_failure_falls_back_to_exact_sqlite(self) -> None:
        """prefer_sqlite=False → live falha → soft fallback devolve hits SQLite do termo."""
        self.cache.upsert_notices(
            [
                _notice(
                    "TEC-1",
                    "Contratação de serviços de tecnologia da informação",
                    uf="MG",
                ),
                _notice("LIM-1", "Contratação de limpeza predial", uf="SP"),
            ]
        )
        client = MagicMock()
        client.consultar_periodo.side_effect = PncpConnectionError("timeout PNCP")
        client.buscar.side_effect = PncpConnectionError("timeout PNCP")
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="tecnologia",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            prefer_sqlite=False,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "sqlite")
        self.assertTrue(result.fallback_reason)
        self.assertTrue(result.live_fetch)
        self.assertFalse(result.hydrated_from_live)
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "TEC-1")
        self.assertIn("dados salvos no cache", result.fallback_reason or "")
        client.consultar_periodo.assert_called_once()

    def test_hybrid_live_failure_best_effort_fold_match(self) -> None:
        """Chip ASCII `saude` vs objeto `saúde`: SQL LIKE miss → fold best-effort."""
        self.cache.upsert_notices(
            [
                _notice(
                    "SAU-1",
                    "Aquisição de insumos de saúde hospitalar",
                    uf="RJ",
                ),
            ]
        )
        client = MagicMock()
        client.consultar_periodo.side_effect = PncpConnectionError("timeout PNCP")
        client.buscar.side_effect = PncpConnectionError("timeout PNCP")
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="saude",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.source, "sqlite")
        self.assertTrue(result.fallback_reason)
        self.assertTrue(result.live_fetch)
        self.assertGreaterEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "SAU-1")

    def test_category_chip_query_tokens_are_short(self) -> None:
        """Atalhos do Radar usam tokens curtos (evita timeout PNCP)."""
        self.assertEqual(
            CATEGORY_CHIP_QUERIES,
            {
                "Tecnologia & TI": "tecnologia",
                "Obras & Engenharia": "obra",
                "Veículos & Autopeças": "veiculo",
                "Saúde & Insumos": "saude",
                "Serviços Gerais": "servicos",
            },
        )
        for query in CATEGORY_CHIP_QUERIES.values():
            self.assertEqual(len(query.split()), 1)
            self.assertEqual(query, query.casefold())
            self.assertNotIn(" ", query)

    def test_term_search_prefers_portal_q_primary(self) -> None:
        """Primário: `/api/search/?q=` (macros/texto) — /proposta não tem `q` no OpenAPI."""
        from src.modules.bidding.pncp_client import BiddingPage

        client = MagicMock()
        client.buscar.return_value = BiddingPage(
            items=[
                _notice("IMP-9", "Aquisição de impressora laser A4", uf="MG"),
                _notice("NB-9", "Aquisição de notebooks Dell", uf="MG"),
                _notice("CAD-9", "Aquisição de cadeira ergonômica", uf="SP"),
            ],
            page=1,
            page_size=10,
            total_records=3,
            total_pages=1,
            remaining_pages=0,
            source="live",
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="impressora",
                status="active",
                uf="MG",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.source, "live")
        self.assertTrue(result.live_fetch)
        self.assertTrue(result.hydrated_from_live)
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "IMP-9")
        self.assertFalse(any(row.control_number.startswith("SIM-") for row in result.items))
        client.buscar.assert_called()
        client.buscar_periodo.assert_not_called()
        self.assertIsNotNone(self.cache.get_by_control("IMP-9"))

    def test_term_search_portal_primary_skips_proposta_on_hit(self) -> None:
        """Portal `/api/search/?q=` com hits → não chama /proposta."""
        from src.modules.bidding.pncp_client import BiddingPage

        client = MagicMock()
        client.buscar.return_value = BiddingPage(
            items=[_notice("NOB-1", "Fornecimento de nobreak 3kVA", uf="RJ")],
            page=1,
            page_size=10,
            total_records=1,
            total_pages=1,
            remaining_pages=0,
            source="live",
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="nobreak",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.source, "live")
        self.assertTrue(result.live_fetch)
        self.assertTrue(result.hydrated_from_live)
        self.assertEqual([row.control_number for row in result.items], ["NOB-1"])
        client.buscar.assert_called_once()
        client.consultar_periodo.assert_not_called()
        client.buscar_periodo.assert_not_called()

    def test_term_search_falls_back_proposta_when_portal_empty(self) -> None:
        """Portal vazio → fallback `/contratacoes/proposta` (filtros nativos)."""
        from src.modules.bidding.pncp_client import BiddingPage

        client = MagicMock()
        client.buscar.return_value = BiddingPage(
            items=[],
            page=1,
            page_size=10,
            total_records=0,
            total_pages=0,
            remaining_pages=0,
            source="live",
        )
        client.consultar_periodo.return_value = BiddingScan(
            items=[_notice("CAD-OK", "Cadeira escolar reforçada", uf="MG")],
            pages_read=1,
            source="live",
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="cadeira",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "CAD-OK")
        client.buscar.assert_called()
        client.consultar_periodo.assert_called_once()
        client.buscar_periodo.assert_not_called()

    def test_term_search_does_not_paginate_dead_portal(self) -> None:
        """Portal 1× falha → soft SQLite; zero buscar_periodo."""
        client = MagicMock()
        client.buscar.side_effect = PncpConnectionError(
            "Falha de conexão com o servidor público do PNCP."
        )
        client.consultar_periodo.side_effect = PncpConnectionError("proposta down")
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="impressora",
                status="active",
            ),
            pncp_client=client,
            db_cache=self.cache,
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.source, "sqlite")
        self.assertTrue(result.fallback_reason)
        self.assertEqual(result.matched, 0)
        self.assertGreaterEqual(client.buscar.call_count, 1)
        client.buscar_periodo.assert_not_called()

    def test_detail_from_sqlite(self) -> None:
        self.cache.upsert_notices([_notice("D1", "SSD NVMe", uf="MG")])

        class _FailPncp:
            def buscar(self, *a, **k):  # noqa: ANN001
                raise AssertionError("no network")

            def consultar_periodo(self, *a, **k):  # noqa: ANN001
                raise AssertionError("no network")

            def buscar_periodo(self, *a, **k):  # noqa: ANN001
                raise AssertionError("no network")

        detail = load_notice_detail(
            "D1",
            pncp_client=_FailPncp(),  # type: ignore[arg-type]
            db_cache=self.cache,
            mode="live",
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(detail.source, "sqlite")
        self.assertEqual(detail.control_number, "D1")
        self.assertTrue(detail.countdown_label)


if __name__ == "__main__":
    unittest.main()
