"""Favoritas/Pipeline server-side, TTL purge e hardening do sync worker."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from src.modules.bidding.analyzer import (
    EditalAudit,
    merge_audit_with_local,
    parse_audit_response,
)
from src.modules.bidding.db_cache import (
    DB_PATH_ENV,
    BiddingDbCache,
    cache_ttl_days,
    reset_engines,
)
from src.modules.bidding.mg_municipalities import load_ibge_lite, municipalities_for_uf
from src.modules.bidding.pncp_client import BRASILIA, BRAZIL_UFS, BiddingNotice, BiddingScan
from src.modules.bidding.pncp_sync_worker import (
    resolve_ufs,
    sync_lock,
    sync_pncp_to_cache,
)


def _notice(control: str, *, uf: str = "MG") -> BiddingNotice:
    return BiddingNotice(
        control_number=control,
        object_text="Aquisição de notebooks",
        estimated_value=Decimal("10000.00"),
        agency_name="Prefeitura",
        uf=uf,
        municipality="Muriaé",
        status_name="Recebendo proposta",
        modality_name="Pregão",
    )


class CacheTtlTests(unittest.TestCase):
    def test_cache_ttl_days_default_and_env(self) -> None:
        prev = os.environ.pop("APEX_CACHE_TTL_DAYS", None)
        try:
            self.assertEqual(cache_ttl_days(), 30)
            os.environ["APEX_CACHE_TTL_DAYS"] = "14"
            self.assertEqual(cache_ttl_days(), 14)
            os.environ["APEX_CACHE_TTL_DAYS"] = "0"
            self.assertEqual(cache_ttl_days(), 1)
        finally:
            if prev is None:
                os.environ.pop("APEX_CACHE_TTL_DAYS", None)
            else:
                os.environ["APEX_CACHE_TTL_DAYS"] = prev


class FavoritesPipelineDbTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_engines()
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "funnel.sqlite3"
        os.environ[DB_PATH_ENV] = str(self.db_path)
        self.cache = BiddingDbCache(self.db_path)

    def tearDown(self) -> None:
        reset_engines()
        self._tmp.cleanup()
        os.environ.pop(DB_PATH_ENV, None)

    def test_favorites_crud(self) -> None:
        self.cache.add_favorite(
            "CTRL-1",
            meta={"agency_name": "PMMG", "uf": "MG", "estimated_value": "5000"},
        )
        items = self.cache.list_favorites()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["control_number"], "CTRL-1")
        self.assertTrue(self.cache.is_favorite("CTRL-1"))
        self.assertTrue(self.cache.remove_favorite("CTRL-1"))
        self.assertEqual(self.cache.list_favorites(), [])

    def test_pipeline_move_across_columns(self) -> None:
        self.cache.upsert_pipeline_card(
            "CTRL-2",
            stage="oportunidades",
            meta={"agency_name": "Pref", "uf": "SP"},
        )
        moved = self.cache.move_pipeline_card("CTRL-2", "analise_edital")
        self.assertIsNotNone(moved)
        self.assertEqual(moved["stage"], "analise_edital")
        cards = self.cache.list_pipeline()
        self.assertEqual(cards["CTRL-2"]["stage"], "analise_edital")
        self.cache.move_pipeline_card("CTRL-2", "em_cotacao")
        self.cache.move_pipeline_card("CTRL-2", "proposta_enviada")
        self.cache.move_pipeline_card("CTRL-2", "vencidas_ganhas")
        self.assertEqual(
            self.cache.list_pipeline()["CTRL-2"]["stage"], "vencidas_ganhas"
        )

    def test_hydrate_favorite_and_pipeline_from_notice_cache(self) -> None:
        notice = _notice("HYDRATE-1")
        notice = notice.model_copy(
            update={
                "object_text": "Aquisição de servidores de tecnologia",
                "agency_name": "Prefeitura de Belo Horizonte",
                "municipality": "Belo Horizonte",
                "estimated_value": Decimal("99999.00"),
                "proposal_close_at": datetime.now(BRASILIA) + timedelta(days=3),
            }
        )
        self.cache.upsert_notices([notice])
        fav = self.cache.add_favorite("HYDRATE-1", meta={})
        self.assertIsNotNone(fav)
        assert fav is not None
        self.assertEqual(fav["agency_name"], "Prefeitura de Belo Horizonte")
        self.assertIn("servidores", fav["executive_summary"].casefold())
        self.assertEqual(fav["estimated_value"], "99999.00")
        self.assertTrue(fav.get("proposal_close_at"))

        card = self.cache.upsert_pipeline_card(
            "HYDRATE-1", stage="oportunidades", meta={}
        )
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card["agency_name"], "Prefeitura de Belo Horizonte")
        self.assertEqual(card["estimated_value"], "99999.00")
        self.assertTrue(card.get("proposal_close_at"))

    def test_overview_interest_filter_and_metrics(self) -> None:
        now = datetime.now(BRASILIA)
        close_today = now.replace(hour=23, minute=30, second=0, microsecond=0)
        if close_today <= now:
            close_today = now + timedelta(minutes=30)
        close_tomorrow = (now + timedelta(days=1)).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        self.cache.upsert_notices(
            [
                BiddingNotice(
                    control_number="TI-1",
                    object_text="Compra de notebooks e tecnologia",
                    estimated_value=Decimal("50000"),
                    agency_name="Pref TI",
                    uf="MG",
                    municipality="BH",
                    proposal_close_at=close_today,
                    status_name="Recebendo proposta",
                ),
                BiddingNotice(
                    control_number="OBRA-1",
                    object_text="Reforma e obras de pavimentação",
                    estimated_value=Decimal("90000"),
                    agency_name="Pref Obras",
                    uf="MG",
                    municipality="Uberlândia",
                    proposal_close_at=close_tomorrow + timedelta(days=1),
                    status_name="Recebendo proposta",
                ),
            ]
        )
        self.cache.upsert_pipeline_card(
            "TI-1", stage="proposta_enviada", meta={"agency_name": "Pref TI"}
        )
        overview = self.cache.overview(today=now, interests=["tecnologia"])
        self.assertGreaterEqual(overview["closing_today_count"], 1)
        self.assertEqual(overview["propostas_pendentes_count"], 1)
        self.assertEqual(overview["interests"], ["tecnologia"])
        controls = [h["control_number"] for h in overview["highlights"]]
        self.assertIn("TI-1", controls)
        self.assertNotIn("OBRA-1", controls)

    def test_overview_ti_excludes_concession_imovel(self) -> None:
        """Chip TI nunca deve trazer concessão de espaço / imóvel comercial."""
        from src.modules.bidding.db_cache import notice_matches_interests

        now = datetime.now(BRASILIA)
        close = now + timedelta(days=2)
        self.cache.upsert_notices(
            [
                BiddingNotice(
                    control_number="TI-NOTEBOOK",
                    object_text="Aquisição de notebooks e servidores de TI",
                    estimated_value=Decimal("40000"),
                    agency_name="Pref TI",
                    uf="MG",
                    municipality="BH",
                    proposal_close_at=close,
                    status_name="Recebendo proposta",
                ),
                BiddingNotice(
                    control_number="CONC-CAFE",
                    object_text=(
                        "Concessão onerosa de espaço físico para cafeteria "
                        "e lanchonete com 85 metros quadrados"
                    ),
                    estimated_value=Decimal("200000"),
                    agency_name="Terminal Rodoviário",
                    uf="MG",
                    municipality="BH",
                    proposal_close_at=close,
                    status_name="Recebendo proposta",
                ),
                BiddingNotice(
                    control_number="LOC-IMOVEL",
                    object_text="Locação de imóvel comercial para exploração",
                    estimated_value=Decimal("90000"),
                    agency_name="Pref Patrimônio",
                    uf="MG",
                    municipality="BH",
                    proposal_close_at=close,
                    status_name="Recebendo proposta",
                ),
            ]
        )
        by_ctrl = {n.control_number: n for n in self.cache.list_all()}
        self.assertTrue(
            notice_matches_interests(by_ctrl["TI-NOTEBOOK"], ["tecnologia"])
        )
        self.assertFalse(
            notice_matches_interests(by_ctrl["CONC-CAFE"], ["tecnologia"])
        )
        self.assertFalse(
            notice_matches_interests(by_ctrl["LOC-IMOVEL"], ["tecnologia"])
        )
        overview = self.cache.overview(today=now, interests=["tecnologia"])
        controls = [h["control_number"] for h in overview["highlights"]]
        self.assertIn("TI-NOTEBOOK", controls)
        self.assertNotIn("CONC-CAFE", controls)
        self.assertNotIn("LOC-IMOVEL", controls)
        capped = self.cache.overview(
            today=now, interests=["tecnologia"], max_value=Decimal("10000")
        )
        self.assertEqual(capped.get("max_value"), "10000.00")
        self.assertEqual(capped["highlights"], [])
        by_uf = self.cache.overview(today=now, interests=["tecnologia"], uf="MG")
        self.assertEqual(by_uf.get("uf"), "MG")
        for row in by_uf.get("highlights") or []:
            self.assertEqual(row.get("uf"), "MG")

    def test_purge_protects_favorites_and_pipeline(self) -> None:
        old = datetime.now(BRASILIA) - timedelta(days=60)
        self.cache.upsert_notices(
            [
                _notice("OLD-ORPHAN"),
                _notice("OLD-FAV"),
                _notice("OLD-PIPE"),
                _notice("FRESH"),
            ]
        )
        # Backdate all then refresh FRESH
        with self.cache.session() as session:
            from src.modules.bidding.db_cache import CachedNoticeRow

            for row in session.scalars(
                __import__("sqlalchemy").select(CachedNoticeRow)
            ).all():
                row.updated_at = old
            session.commit()
        self.cache.upsert_notices([_notice("FRESH")])
        self.cache.add_favorite("OLD-FAV", meta={"uf": "MG"})
        self.cache.upsert_pipeline_card("OLD-PIPE", stage="oportunidades")

        result = self.cache.purge_expired_notices(ttl_days=14)
        self.assertGreaterEqual(result["deleted"], 1)
        remaining = {n.control_number for n in self.cache.list_all()}
        self.assertIn("OLD-FAV", remaining)
        self.assertIn("OLD-PIPE", remaining)
        self.assertIn("FRESH", remaining)
        self.assertNotIn("OLD-ORPHAN", remaining)

    def test_migrate_favorites_and_pipeline(self) -> None:
        written = self.cache.migrate_favorites(
            [
                {"control_number": "A", "uf": "RJ"},
                {"control_number": "B", "agency_name": "X"},
            ]
        )
        self.assertEqual(written, 2)
        written_p = self.cache.migrate_pipeline(
            {
                "A": {"stage": "identificada", "uf": "RJ"},
                "C": {"stage": "cotada"},
            }
        )
        self.assertEqual(written_p, 2)
        self.assertEqual(self.cache.list_pipeline()["A"]["stage"], "oportunidades")
        self.assertEqual(self.cache.list_pipeline()["C"]["stage"], "em_cotacao")


class SyncHardeningTests(unittest.TestCase):
    def test_resolve_ufs_national_tokens(self) -> None:
        self.assertEqual(resolve_ufs(["BR"]), tuple(BRAZIL_UFS))
        self.assertEqual(resolve_ufs(["ALL"]), tuple(BRAZIL_UFS))
        self.assertEqual(resolve_ufs(["MG", "SP"]), ("MG", "SP"))

    def test_sync_continues_on_keyword_error(self) -> None:
        reset_engines()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "sync.sqlite3"
            cache = BiddingDbCache(db)
            client = MagicMock()

            def _buscar(term, **kwargs):
                if term == "fail":
                    from src.modules.bidding.pncp_client import PncpError

                    raise PncpError("boom")
                return BiddingScan(items=[_notice(f"OK-{term}")], pages_read=1, source="live")

            client.buscar_periodo.side_effect = _buscar
            client.consultar_periodo.return_value = BiddingScan(
                items=[], pages_read=0, source="live"
            )
            report = sync_pncp_to_cache(
                keywords=["fail", "ok"],
                ufs=(),
                pncp_client=client,
                db_cache=cache,
                use_lock=False,
                max_retries=0,
                purge=False,
            )
            self.assertEqual(len(report.errors), 1)
            self.assertGreaterEqual(report.upserted, 1)
            self.assertIsNotNone(cache.get_by_control("OK-ok"))

    def test_lockfile_single_flight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "sync.lock"
            with sync_lock(lock, enabled=True) as first:
                self.assertTrue(first)
                with sync_lock(lock, enabled=True) as second:
                    self.assertFalse(second)


class IbgeLiteGeoTests(unittest.TestCase):
    def test_ibge_lite_loaded_for_sp(self) -> None:
        lite = load_ibge_lite()
        self.assertIn("SP", lite)
        self.assertIn("São Paulo", lite["SP"])

    def test_municipalities_for_uf_non_mg(self) -> None:
        payload = municipalities_for_uf("SP", query="paulo", limit=20)
        self.assertEqual(payload["uf"], "SP")
        self.assertIn("ibge_chunk", payload["source"])
        self.assertGreaterEqual(int(payload.get("chunk_count") or 0), 640)
        self.assertTrue(payload["free_text"])
        self.assertTrue(any(n == "São Paulo" for n in payload["names"]))


class UnifiedAuditTests(unittest.TestCase):
    def test_parse_structured_grok_json(self) -> None:
        notice = _notice("AUD-1")
        text = """
        {
          "requisitos_tecnicos": "SSD NVMe",
          "prazos_entrega": "30 dias",
          "riscos": "Atraso",
          "risk_alerts": ["Garantia curta", "Marca restrita"],
          "market_estimate_brl": 8000,
          "price_suggestion_brl": 9000,
          "viability": "alta",
          "estimated_margin_pct": 20,
          "margin_note": "ok"
        }
        """
        audit = parse_audit_response(
            text,
            notice=notice,
            market_estimate=Decimal("8000"),
            local_margin_pct=Decimal("18.50"),
        )
        self.assertTrue(audit.ok)
        self.assertEqual(audit.estimated_margin_pct, Decimal("18.50"))
        self.assertEqual(audit.local_margin_pct, Decimal("18.50"))
        self.assertEqual(audit.risk_alerts[0], "Garantia curta")
        self.assertEqual(audit.price_suggestion_brl, Decimal("9000"))
        self.assertEqual(audit.viability, "alta")

    def test_merge_audit_with_local(self) -> None:
        audit = EditalAudit(
            control_number="X",
            requisitos_tecnicos="a",
            prazos_entrega="b",
            riscos="c",
            estimated_margin_pct=Decimal("5.00"),
            viability="",
        )
        merged = merge_audit_with_local(
            audit,
            local_margin_pct=Decimal("22.00"),
            local_cost=Decimal("1000"),
            local_viability="alta",
        )
        self.assertEqual(merged.estimated_margin_pct, Decimal("22.00"))
        self.assertEqual(merged.local_margin_pct, Decimal("22.00"))
        self.assertEqual(merged.viability, "alta")


if __name__ == "__main__":
    unittest.main()
