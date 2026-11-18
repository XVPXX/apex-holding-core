"""Fornecedores, habilitação, prazos, CSV, proposta e status de sync."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from src.modules.bidding.company_profile import (
    best_quotes_for_margin,
    save_supplier,
    save_supplier_quote,
)
from src.modules.bidding.db_cache import BiddingDbCache
from src.modules.bidding.ops_desk import (
    deadline_warnings,
    favorites_csv,
    notice_doc_block,
    pipeline_csv,
    read_sync_status,
    record_sync_status,
    compliance_file_path,
    render_proposal_html,
    save_compliance,
    store_compliance_file,
)


class OpsDeskTests(unittest.TestCase):
    def test_best_quote_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ops.sqlite3")
            supplier = save_supplier({"name": "Atacado Sul", "cnpj": "000", "contact": "11"}, path)
            save_supplier_quote(
                {
                    "control_number": "ED-1",
                    "item_number": 1,
                    "supplier_id": supplier["id"],
                    "supplier_name": "Atacado Sul",
                    "unit_cost": "12.00",
                    "freight": "2",
                },
                path,
            )
            save_supplier_quote(
                {
                    "control_number": "ED-1",
                    "item_number": 1,
                    "supplier_name": "Outro",
                    "unit_cost": "9.00",
                    "freight": "1",
                },
                path,
            )
            best = best_quotes_for_margin("ED-1", db_path=path)
            self.assertEqual(len(best), 1)
            self.assertEqual(best[0]["unit_cost"], "9.00")

    def test_expired_document_blocks_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "docs.sqlite3")
            yesterday = (date.today() - timedelta(days=1)).isoformat()
            save_compliance({"code": "fgts", "expires_on": yesterday, "file_ref": "fgts.pdf"}, path)
            block = notice_doc_block(path)
            self.assertTrue(block["blocked"])
            self.assertIn("CRF FGTS", block["expired"])

    def test_pipeline_deadline_warning_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "pipe.sqlite3")
            cache = BiddingDbCache(path)
            soon = (date.today() + timedelta(days=2)).isoformat()
            cache.upsert_pipeline_card(
                "PZ-1",
                stage="analise_edital",
                meta={"proposal_deadline": soon, "agency_name": "Órgão"},
            )
            warnings = deadline_warnings(path)
            self.assertTrue(any(row["control_number"] == "PZ-1" for row in warnings))
            csv_body = pipeline_csv(path)
            self.assertIn("proposal_deadline", csv_body)
            self.assertIn("PZ-1", csv_body)
            fav = favorites_csv(path)
            self.assertIn("control_number", fav)

    def test_proposal_html_and_sync_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "prop.sqlite3")
            save_supplier_quote(
                {
                    "control_number": "PROP-1",
                    "item_number": 2,
                    "supplier_name": "Loja",
                    "unit_cost": "10",
                    "freight": "0",
                },
                path,
            )
            from src.modules.bidding.company_profile import save_offer_sheet
            from src.modules.bidding.ops_desk import reais_por_extenso, render_cost_sheet_html

            save_offer_sheet(
                {
                    "control_number": "PROP-1",
                    "validity_days": 60,
                    "delivery": "30 dias",
                    "payment": "Conforme o edital",
                    "items": {"2": {"sale_unit_price": "25.50", "brand_model": "Marca X"}},
                },
                path,
            )
            html = render_proposal_html("PROP-1", path)
            self.assertIn("PROP-1", html)
            self.assertNotIn("Loja", html)
            self.assertNotIn("Custo unitário", html)
            self.assertIn("Imprimir", html)
            self.assertIn("Marca X", html)
            self.assertIn("todos os tributos", html)
            self.assertIn("R$ 25,50", html)
            self.assertNotIn("RASCUNHO", html)
            self.assertIn("Conforme especificações do Termo de Referência", html)
            self.assertEqual(reais_por_extenso("126080"), "cento e vinte e seis mil e oitenta reais")
            sheet = render_cost_sheet_html("PROP-1", path)
            self.assertIn("Loja", sheet)
            self.assertIn("Planilha de custos", sheet)
            record_sync_status(ok=True, upserted=3, message="ok", db_path=path)
            status = read_sync_status(path)
            self.assertTrue(status["ok"])
            self.assertEqual(status["upserted"], 3)
            self.assertIsNotNone(status["finished_at"])

    def test_proposal_without_cost_or_brand_is_a_draft(self) -> None:
        from src.modules.bidding.db_cache import BiddingDbCache
        from src.modules.bidding.ops_desk import _clip_words, render_proposal_html

        self.assertEqual(
            _clip_words("MICROCOMPUTADOR INTERMEDIARIO COM OFFICE HOME AND BUSINESS", 36),
            "MICROCOMPUTADOR INTERMEDIARIO COM…",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "draft.sqlite3")
            BiddingDbCache(path).save_official_items(
                "SEM-CUSTO",
                [
                    {
                        "item_number": 1,
                        "description": "Computador de mesa. Processador de 14 núcleos e o restante da especificação.",
                        "quantity": "30",
                        "unit_measure": "UNIDADE (UN)",
                        "unit_estimate": "11868.61",
                    }
                ],
            )
            html = render_proposal_html("SEM-CUSTO", path)
            self.assertIn("RASCUNHO – não enviar", html)
            self.assertIn("falta a cotação de custo", html)
            self.assertIn("falta marca e modelo", html)
            self.assertIn("Computador de mesa conforme especificações do Termo de Referência.", html)
            self.assertNotIn("Processador de 14 núcleos", html.split("spec-full")[0])
            self.assertIn("Ver texto completo", html)

    def test_compliance_upload_stays_inside_data_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ops.sqlite3")
            os.environ["APEX_COMPLIANCE_DIR"] = str(Path(tmp) / "docs")
            try:
                saved = store_compliance_file(
                    "fgts",
                    "crf fgts.pdf",
                    b"%PDF-1.4\n%",
                    path,
                )
            finally:
                os.environ.pop("APEX_COMPLIANCE_DIR", None)
            self.assertIn("fgts", saved["file_ref"])
            os.environ["APEX_COMPLIANCE_DIR"] = str(Path(tmp) / "docs")
            try:
                found = compliance_file_path("fgts", path)
            finally:
                os.environ.pop("APEX_COMPLIANCE_DIR", None)
            self.assertIsNotNone(found)
            assert found is not None
            self.assertTrue(found[0].is_file())
            self.assertEqual(found[0].read_bytes()[:4], b"%PDF")
            with self.assertRaises(ValueError):
                os.environ["APEX_COMPLIANCE_DIR"] = str(Path(tmp) / "docs")
                try:
                    store_compliance_file("fgts", "nota.txt", b"texto", path)
                finally:
                    os.environ.pop("APEX_COMPLIANCE_DIR", None)


if __name__ == "__main__":
    unittest.main()
