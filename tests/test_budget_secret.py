"""Orçamento sigiloso (Lei 14.133) — parse PNCP, métricas e serialização."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from src.modules.bidding.dashboard import build_metrics, serialize_notice
from src.modules.bidding.db_cache import BiddingDbCache, reset_engines
from src.modules.bidding.market_matcher import build_arbitration_panel, panel_to_dict
from src.modules.bidding.market_pricing import (
    build_search_links_for_query,
    suggested_bid_from_cogs,
)
from src.modules.bidding.pncp_client import (
    BiddingNotice,
    parse_estimated_money,
    parse_lot_item,
    parse_notice,
)


class BudgetSecretTests(unittest.TestCase):
    def test_parse_estimated_money_sigiloso_string(self) -> None:
        value, secret = parse_estimated_money("Sigiloso")
        self.assertIsNone(value)
        self.assertTrue(secret)

    def test_parse_estimated_money_zero_is_secret(self) -> None:
        value, secret = parse_estimated_money(0)
        self.assertIsNone(value)
        self.assertTrue(secret)

    def test_parse_estimated_money_flag(self) -> None:
        value, secret = parse_estimated_money(1500, secret_flag=True)
        self.assertIsNone(value)
        self.assertTrue(secret)

    def test_parse_estimated_money_public(self) -> None:
        value, secret = parse_estimated_money("12345.67")
        self.assertEqual(value, Decimal("12345.67"))
        self.assertFalse(secret)

    def test_parse_notice_and_lot_item_orcamento_sigiloso(self) -> None:
        notice = parse_notice(
            {
                "numeroControlePNCP": "02940523000143-1-000062/2026",
                "objetoCompra": "Medicamentos",
                "valorTotalEstimado": 0,
                "orcamentoSigiloso": True,
                "orgaoEntidade": {"razaoSocial": "SEAD"},
                "unidadeOrgao": {"ufSigla": "MS", "municipioNome": "Campo Grande"},
            }
        )
        self.assertTrue(notice.budget_secret)
        self.assertIsNone(notice.estimated_value)

        item = parse_lot_item(
            {
                "numeroItem": 1,
                "descricao": "Itraconazol 100 mg",
                "quantidade": 10,
                "valorUnitarioEstimado": 0,
                "valorTotal": 0,
                "orcamentoSigiloso": True,
            }
        )
        self.assertTrue(item.budget_secret)
        self.assertIsNone(item.unit_estimate)
        self.assertIsNone(item.line_total)

    def test_serialize_and_metrics_exclude_secret(self) -> None:
        secret = BiddingNotice(
            control_number="S-1",
            estimated_value=None,
            budget_secret=True,
            uf="MG",
        )
        public = BiddingNotice(
            control_number="P-1",
            estimated_value=Decimal("1000.00"),
            budget_secret=False,
            uf="MG",
        )
        row = serialize_notice(secret)
        self.assertTrue(row.budget_secret)
        self.assertIsNone(row.estimated_value)

        metrics = build_metrics([secret, public])
        self.assertEqual(metrics.total_estimated_value, "1000.00")

    def test_cache_overview_excludes_zero_legacy(self) -> None:
        reset_engines()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cache.sqlite3"
            cache = BiddingDbCache(db)
            cache.upsert_notices(
                [
                    BiddingNotice(
                        control_number="LEGACY-0",
                        estimated_value=Decimal("0"),
                        budget_secret=False,
                        uf="MG",
                        status_name="Divulgada no PNCP",
                    ),
                    BiddingNotice(
                        control_number="PUBLIC-1",
                        estimated_value=Decimal("2500.50"),
                        budget_secret=False,
                        uf="MG",
                        status_name="Divulgada no PNCP",
                    ),
                ]
            )
            overview = cache.overview()
            self.assertEqual(overview["estimated_pipeline_value"], "2500.50")
            self.assertGreaterEqual(int(overview.get("budget_secret_count") or 0), 1)
            loaded = cache.get_by_control("LEGACY-0")
            assert loaded is not None
            self.assertTrue(loaded.budget_secret)
            self.assertIsNone(loaded.estimated_value)

    def test_secret_panel_auto_suggested_bid_from_cogs(self) -> None:
        notice = BiddingNotice(
            control_number="SECRET-NOTEBOOKS",
            object_text="Aquisição de 10 notebooks",
            estimated_value=None,
            budget_secret=True,
        )
        panel = build_arbitration_panel(notice)
        self.assertTrue(panel.budget_secret)
        self.assertEqual(panel.estimated_acquisition_cost, Decimal("45000.00"))
        self.assertEqual(panel.target_margin_pct, Decimal("20"))
        # 45000 / 0.8 = 56250
        self.assertEqual(panel.suggested_bid_value, Decimal("56250.00"))
        self.assertIsNone(panel.max_bid_value)
        payload = panel_to_dict(panel)
        self.assertEqual(payload["suggested_bid_value"], "56250.00")
        self.assertEqual(payload["target_margin_pct"], "20.00")
        note = (payload["note"] or "").casefold()
        self.assertIn("proposta sugerida", note)
        self.assertIn("sem âncora manual", note)
        self.assertNotIn("informe uma âncora", note)
        self.assertNotIn("use a âncora manual", note)

    def test_suggested_bid_formula_and_single_winner_link(self) -> None:
        self.assertEqual(
            suggested_bid_from_cogs(Decimal("1000"), target_margin_pct=Decimal("20")),
            Decimal("1250.00"),
        )
        links = build_search_links_for_query("Notebook 15")
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].store_name, "Google Shopping")
        self.assertIn("tbm=shop", links[0].url)
        self.assertNotIn("kabum", links[0].url.casefold())
        self.assertNotIn("mercadolivre", links[0].url.casefold())
        self.assertNotIn("amazon.com", links[0].url.casefold())


if __name__ == "__main__":
    unittest.main()
