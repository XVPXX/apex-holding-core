"""Quantidade e preço unitário oficiais do PNCP.

O pregão 02994421000100-1-000063/2026 (Muriaé, computadores) publica
30 unidades a R$ 11.868,61, não quantidade 1 a R$ 184.997,78.
"""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from pathlib import Path

from src.modules.bidding.arbitrage_engine import evaluate_lot_arbitrage
from src.modules.bidding.pncp_client import BiddingNotice, parse_lot_items

FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "pncp_muriae_063_2026_itens.json"
)
CONTROL = "02994421000100-1-000063/2026"


class MuriaeItemQuantityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.items = parse_lot_items(self.payload)

    def test_official_payload_keeps_thirty_desktops(self) -> None:
        self.assertEqual(len(self.items), 2)
        desktops, notebook = self.items
        self.assertEqual(desktops.item_number, 1)
        self.assertEqual(desktops.quantity, Decimal("30"))
        self.assertEqual(desktops.unit_estimate, Decimal("11868.6100"))
        self.assertEqual(desktops.line_total, Decimal("356058.30"))
        self.assertEqual(desktops.unit_measure, "UNIDADE (UN)")
        self.assertFalse(desktops.quantity_uncertain)
        self.assertEqual(notebook.quantity, Decimal("1"))
        self.assertEqual(notebook.unit_estimate, Decimal("13937.2600"))
        self.assertEqual(notebook.line_total, Decimal("13937.26"))
        self.assertFalse(notebook.quantity_uncertain)
        self.assertEqual(
            desktops.line_total + notebook.line_total,
            Decimal("369995.56"),
        )

    def test_supplier_cost_is_unit_times_quantity_plus_freight(self) -> None:
        notice = BiddingNotice(
            control_number=CONTROL,
            object_text="Aquisição de computadores e notebook",
            estimated_value=Decimal("369995.56"),
            agency_name="FUNDACAO DE CULTURA E ARTE DE MURIAE",
            uf="MG",
        )
        result = evaluate_lot_arbitrage(
            notice,
            official_items=self.items,
            supplier_quotes=[
                {
                    "item_number": 1,
                    "supplier_name": "Atacado Zona da Mata",
                    "unit_cost": "4200.00",
                    "freight": "80.00",
                }
            ],
            tax_regime="mei",
        )
        desktops = result.line_items[0]
        notebook = result.line_items[1]
        # 4200 × 30 + 80 = 126080. Não é 4200 contra o total do item.
        self.assertEqual(desktops.quantity, 30)
        self.assertEqual(desktops.market_line_cost, Decimal("126080.00"))
        self.assertEqual(desktops.cost_basis, "supplier")
        self.assertIsNotNone(desktops.margin_pct)
        assert desktops.margin_pct is not None
        self.assertLess(desktops.margin_pct, Decimal("70"))
        self.assertNotEqual(desktops.margin_pct, Decimal("97.69"))
        self.assertNotEqual(notebook.cost_basis, "supplier")
        self.assertIsNone(result.estimated_gross_margin_pct)
        self.assertNotEqual(result.viability, "alta")
        self.assertNotIn("97", result.viability_label)

    def test_qty_one_with_huge_unit_does_not_publish_a_margin(self) -> None:
        bogus = parse_lot_items(
            [
                {
                    "numeroItem": 1,
                    "descricao": "computadores",
                    "quantidade": 1,
                    "unidadeMedida": "UNIDADE (UN)",
                    "valorUnitarioEstimado": 184997.78,
                    "valorTotal": 184997.78,
                    "orcamentoSigiloso": False,
                }
            ]
        )
        self.assertTrue(bogus[0].quantity_uncertain)
        notice = BiddingNotice(
            control_number=CONTROL,
            object_text="computadores",
            estimated_value=Decimal("184997.78"),
        )
        result = evaluate_lot_arbitrage(
            notice,
            official_items=bogus,
            supplier_quotes=[
                {
                    "item_number": 1,
                    "supplier_name": "Atacado",
                    "unit_cost": "4280.00",
                    "freight": "0",
                }
            ],
            tax_regime="mei",
        )
        self.assertIsNone(result.line_items[0].margin_pct)
        self.assertIsNone(result.estimated_gross_margin_pct)
        self.assertTrue(result.quantity_warnings)
        self.assertNotEqual(result.viability, "alta")


if __name__ == "__main__":
    unittest.main()
