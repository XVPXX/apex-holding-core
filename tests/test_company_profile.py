"""Perfil comercial, relevância por CNAE, cotação e auth de bind."""

from __future__ import annotations

import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from src.core.dashboard_app import auth_token_for_host
from src.modules.bidding.company_profile import (
    ensure_seed,
    load_active_profile,
    relevance_for_notice,
    save_active_profile,
    save_supplier_quote,
)
from src.modules.bidding.market_matcher import build_arbitration_panel
from src.modules.bidding.pncp_client import BiddingNotice


class ProfileStoreTests(unittest.TestCase):
    def test_seed_is_editable_data_not_a_hard_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "profile.sqlite3")
            seeded = ensure_seed(path)
            self.assertIn("4751-2/01", seeded["cnaes"])
            self.assertEqual(seeded["uf"], "MG")
            self.assertNotEqual(seeded["display_name"], "Perfil inicial")
            self.assertIn("/", seeded["cnpj"])
            self.assertTrue(seeded["address"])
            saved = save_active_profile(
                {
                    "display_name": "Outra conta",
                    "city": "Campinas",
                    "uf": "SP",
                    "ufs": ["SP", "MG"],
                    "tax_regime": "me",
                    "tax_percent": "8.5",
                    "cnaes": ["4754-7/01"],
                    "primary_cnae": "4754-7/01",
                    "alerts": {"keywords": "mesa, cadeira", "ufs": ["SP"], "enabled": True},
                },
                path,
            )
            again = load_active_profile(path)
            self.assertEqual(again["id"], saved["id"])
            self.assertEqual(again["city"], "Campinas")
            self.assertEqual(again["cnaes"], ["4754-7/01"])
            self.assertEqual(again["search_terms"], ["mesa", "cadeira"])
            self.assertEqual(again["tax_percent"], "8.50")
            from src.modules.bidding.company_profile import list_supplier_quotes, save_supplier

            save_supplier({"name": "Atacado Zona da Mata", "cnpj": "00"}, path)
            save_supplier_quote(
                {
                    "control_number": "DEMO-1",
                    "item_number": 1,
                    "supplier_name": "Atacado Zona da Mata",
                    "unit_cost": "4200",
                    "freight": "80",
                },
                path,
            )
            ensure_seed(path)
            self.assertEqual(list_supplier_quotes("DEMO-1", db_path=path), [])

    def test_relevance_prefers_goods_me_epp_in_profile_uf(self) -> None:
        profile = {
            "city": "Muriaé",
            "uf": "MG",
            "ufs": ["MG"],
            "cnaes": ["4789-0/05", "4751-2/01"],
            "alerts": {},
        }
        strong = BiddingNotice(
            control_number="REL-1",
            object_text=(
                "Pregão para aquisição de material de limpeza e detergente, "
                "exclusivo para ME/EPP nos termos da LC 123 art. 48"
            ),
            modality_name="Pregão - Eletrônico",
            uf="MG",
            municipality="Muriaé",
        )
        weak = BiddingNotice(
            control_number="REL-2",
            object_text="Prestação de serviços de vigilância armada",
            modality_name="Concorrência",
            uf="RS",
            municipality="Porto Alegre",
        )
        high = relevance_for_notice(strong, profile)
        low = relevance_for_notice(weak, profile)
        self.assertGreaterEqual(high["score"], 70)
        self.assertLess(low["score"], high["score"])
        self.assertIn("ME/EPP (LC 123)", high["reasons"])


class SupplierMarginTests(unittest.TestCase):
    def test_catalog_is_not_high_viability_supplier_quote_is(self) -> None:
        notice = BiddingNotice(
            control_number="Q-1",
            object_text="Aquisição de 10 notebooks",
            estimated_value=Decimal("60000.00"),
        )
        catalog = build_arbitration_panel(notice)
        self.assertEqual(catalog.viability, "cotacao")
        self.assertIn("catálogo", catalog.viability_label.casefold())

        quoted = build_arbitration_panel(
            notice,
            supplier_quotes=[
                {
                    "item_number": 1,
                    "supplier_name": "Atacado Sul",
                    "unit_cost": "4000.00",
                    "freight": "500.00",
                }
            ],
            tax_percent=Decimal("6"),
        )
        self.assertEqual(quoted.viability, "alta")
        self.assertTrue(any(line.cost_basis == "supplier" for line in quoted.line_items))
        # Sem regime: percentual informado entra. 10*4000 + 500 + 6% de 60000.
        self.assertEqual(quoted.estimated_gross_margin_pct, Decimal("26.50"))

        mei = build_arbitration_panel(
            notice,
            supplier_quotes=[
                {
                    "item_number": 1,
                    "supplier_name": "Atacado Sul",
                    "unit_cost": "4000.00",
                    "freight": "500.00",
                }
            ],
            tax_percent=Decimal("6"),
            tax_regime="mei",
        )
        # DAS mensal não reduz a margem do edital: (60000-40500)/60000 = 32.5%
        self.assertEqual(mei.estimated_gross_margin_pct, Decimal("32.50"))
        self.assertIn("DAS mensal", mei.line_items[0].note)

    def test_quote_roundtrip_uses_profile_tax(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "q.sqlite3")
            ensure_seed(path)
            saved = save_supplier_quote(
                {
                    "control_number": "PNCP-1",
                    "item_number": 2,
                    "supplier_name": "Loja A",
                    "unit_cost": "10,50",
                    "freight": "3",
                },
                path,
            )
            self.assertEqual(saved["unit_cost"], "10.50")
            self.assertEqual(saved["freight"], "3.00")
            self.assertEqual(saved["tax_regime"], "mei")


class UfFillTests(unittest.TestCase):
    def test_keeps_paging_when_early_pages_miss_the_uf(self) -> None:
        from src.modules.bidding.pncp_client import BiddingNotice, BiddingPage, PncpClient

        client = PncpClient(timeout=1, use_cache=False)
        calls: list[int] = []

        def fake_buscar(q: str = "", **kwargs):
            page = int(kwargs["pagina"])
            calls.append(page)
            uf = "MG" if page >= 3 else "SP"
            notice = BiddingNotice(
                control_number=f"C-{page}",
                object_text="notebook",
                uf=uf,
                modality_name="Pregão Eletrônico",
            )
            return BiddingPage(
                items=[notice],
                page=page,
                page_size=10,
                total_pages=6,
                total_records=6,
            )

        client.buscar = fake_buscar  # type: ignore[method-assign]
        scan = client.buscar_periodo("notebook", uf="MG", max_pages=1, somente_ativas=False)
        self.assertGreaterEqual(max(calls), 3)
        self.assertTrue(scan.items)
        self.assertTrue(all(item.uf == "MG" for item in scan.items) or "MG" in scan.note)
        self.assertIn("MG", scan.note)


class BindAuthTests(unittest.TestCase):
    def test_loopback_skips_token_other_hosts_require_it(self) -> None:
        self.assertIsNone(auth_token_for_host("127.0.0.1"))
        with patch.dict(os.environ, {"APEX_AUTH_TOKEN": ""}, clear=False):
            os.environ.pop("APEX_AUTH_TOKEN", None)
            with self.assertRaises(RuntimeError):
                auth_token_for_host("0.0.0.0")
        with patch.dict(os.environ, {"APEX_AUTH_TOKEN": "segredo"}, clear=False):
            self.assertEqual(auth_token_for_host("0.0.0.0"), "segredo")


if __name__ == "__main__":
    unittest.main()
