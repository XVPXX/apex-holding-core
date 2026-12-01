"""A oferta precisa ser o produto do edital, não um item parecido."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path

from src.modules.bidding.spec_match import (
    choose_compatible_price,
    evaluate_offer,
    is_equipment_spec,
    parse_requirements,
    query_from_requirements,
    quote_counts_for_margin,
)

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "pncp_muriae_063_2026_specs.json"


class SpecMatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        payload = json.loads(_FIXTURE.read_text(encoding="utf-8"))
        cls.desktop = payload["1"]
        cls.notebook = payload["2"]
        cls.desktop_reqs = parse_requirements(cls.desktop)
        cls.notebook_reqs = parse_requirements(cls.notebook)

    def test_desktop_query_uses_the_computer_not_the_sata_slot(self) -> None:
        self.assertTrue(is_equipment_spec(self.desktop_reqs))
        ids = {item.id for item in self.desktop_reqs}
        self.assertIn("cpu_passmark", ids)
        self.assertIn("cpu_cores", ids)
        self.assertIn("os", ids)
        self.assertIn("office", ids)
        query = query_from_requirements(self.desktop_reqs)
        self.assertIn("microcomputador", query)
        self.assertNotIn("sata", query.casefold())
        self.assertNotIn("2.5", query)
        passmark = next(item for item in self.desktop_reqs if item.id == "cpu_passmark")
        self.assertEqual(passmark.minimum, "31500")

    def test_notebook_checklist_keeps_the_decisive_specs(self) -> None:
        ids = {item.id for item in self.notebook_reqs}
        for required in ("cpu_passmark", "cpu_cores", "ram", "ram_type", "storage", "storage_type", "gpu", "os", "office"):
            self.assertIn(required, ids)
        ram = next(item for item in self.notebook_reqs if item.id == "ram")
        self.assertEqual(ram.minimum, "16")
        query = query_from_requirements(self.notebook_reqs)
        self.assertIn("notebook", query)
        self.assertIn("RTX 4050", query)
        self.assertNotIn("sata", query.casefold())

    def test_sata_disk_and_generic_notebook_do_not_count(self) -> None:
        disk = evaluate_offer('equipamento SATA III 2.5"', self.desktop_reqs)
        self.assertNotEqual(disk["status"], "compativel")
        self.assertFalse(disk["counts_for_margin"])
        self.assertTrue(disk["failed"])

        generic = evaluate_offer("Notebook 16GB NVMe M.2", self.notebook_reqs)
        self.assertNotEqual(generic["status"], "compativel")
        self.assertFalse(generic["counts_for_margin"])
        self.assertTrue(generic["unknown"] or generic["failed"])

        priced = choose_compatible_price(
            [
                {"title": 'equipamento SATA III 2.5"', "price": 350.0},
                {"title": "Notebook 16GB NVMe M.2", "price": 4500.0},
            ],
            self.notebook_reqs,
        )
        self.assertIsNone(priced[0])
        self.assertIn("Nenhum produto compatível encontrado", priced[1])

    def test_named_cpu_uses_passmark_table_and_a_full_match_counts(self) -> None:
        offer = (
            "Microcomputador SFF Dell OptiPlex Core i5-14600 14 nucleos 20 threads "
            "4.8 GHz 24 MB de cache Windows 11 Pro Office Home and Business "
            "8 portas USB TPM 2.0 geracao atual"
        )
        verdict = evaluate_offer(
            offer,
            self.desktop_reqs,
            passmark_table={"Intel Core i5-14600": 32000},
        )
        self.assertEqual(verdict["status"], "compativel", verdict)
        self.assertTrue(verdict["counts_for_margin"])

        weak = evaluate_offer(
            offer.replace("Core i5-14600", "Core i5-12400"),
            self.desktop_reqs,
            passmark_table={"Intel Core i5-12400": 19000},
        )
        self.assertEqual(weak["status"], "incompativel")
        self.assertFalse(weak["counts_for_margin"])

    def test_manual_quote_needs_brand_and_every_requirement(self) -> None:
        ids = [item.id for item in self.desktop_reqs]
        self.assertFalse(quote_counts_for_margin({"brand_model": "", "requirements_ack": ids}, self.desktop_reqs))
        self.assertFalse(
            quote_counts_for_margin(
                {"brand_model": "A definir na habilitação", "requirements_ack": ids},
                self.desktop_reqs,
            )
        )
        self.assertFalse(
            quote_counts_for_margin({"brand_model": "Dell OptiPlex", "requirements_ack": ids[:-1]}, self.desktop_reqs)
        )
        self.assertTrue(
            quote_counts_for_margin({"brand_model": "Dell OptiPlex", "requirements_ack": ids}, self.desktop_reqs)
        )
        self.assertTrue(quote_counts_for_margin({"unit_cost": "10"}, parse_requirements("SSD 500GB NVMe M.2")))

    def test_equipment_spec_is_not_priced_as_a_generic_catalog_item(self) -> None:
        from src.modules.bidding.market_pricing import resolve_market_quote

        desktop = resolve_market_quote(self.desktop)
        notebook = resolve_market_quote(self.notebook)
        assert desktop is not None and notebook is not None
        self.assertIsNone(desktop.unit_price)
        self.assertIsNone(notebook.unit_price)
        self.assertNotIn("sata", desktop.query_string.casefold())
        self.assertNotIn("2.5", desktop.query_string)
        self.assertIn("Nenhum produto compatível encontrado", desktop.note)
        self.assertIn("Nenhum produto compatível encontrado", notebook.note)
        ssd = resolve_market_quote("SSD 500GB NVMe M.2")
        assert ssd is not None
        self.assertIsNotNone(ssd.unit_price)

    def test_unconfirmed_quote_does_not_feed_the_margin(self) -> None:
        import tempfile

        from src.modules.bidding.company_profile import best_quotes_for_margin, save_supplier_quote

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "quotes.sqlite3")
            save_supplier_quote(
                {
                    "control_number": "MURIAE",
                    "item_number": 1,
                    "supplier_name": "Loja",
                    "brand_model": "Dell OptiPlex",
                    "unit_cost": "9000",
                    "requirements_ack": [],
                },
                path,
            )
            blocked = best_quotes_for_margin("MURIAE", db_path=path, descriptions={1: self.desktop})
            self.assertEqual(blocked, [])
            save_supplier_quote(
                {
                    "control_number": "MURIAE",
                    "item_number": 1,
                    "supplier_name": "Loja",
                    "brand_model": "Dell OptiPlex",
                    "unit_cost": "9100",
                    "requirements_ack": [item.id for item in self.desktop_reqs],
                },
                path,
            )
            ready = best_quotes_for_margin("MURIAE", db_path=path, descriptions={1: self.desktop})
            self.assertEqual(len(ready), 1)
            self.assertEqual(ready[0]["unit_cost"], "9100.00")

    def test_grok_adds_a_requirement_only_when_the_key_exists(self) -> None:
        class _Client:
            def complete(self, prompt: str, **kwargs: object) -> object:
                class _Done:
                    text = '[{"id":"warranty","label":"Garantia de 12 meses","kind":"presence","minimum":"12","expected":"garantia"}]'

                return _Done()

        bare = parse_requirements("Notebook com Windows 11 Pro")
        self.assertNotIn("warranty", {item.id for item in bare})
        os.environ["XAI_API_KEY"] = "test-key"
        try:
            enriched = parse_requirements("Notebook com Windows 11 Pro", grok_client=_Client())
        finally:
            os.environ.pop("XAI_API_KEY", None)
        self.assertIn("warranty", {item.id for item in enriched})


if __name__ == "__main__":
    unittest.main()
