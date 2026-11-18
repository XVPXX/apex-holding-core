"""Fornecedores, habilitação, prazos, CSV, proposta e status de sync."""

from __future__ import annotations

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
    render_proposal_html,
    save_compliance,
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
            html = render_proposal_html("PROP-1", path)
            self.assertIn("PROP-1", html)
            self.assertIn("Loja", html)
            self.assertIn("Imprimir", html)
            record_sync_status(ok=True, upserted=3, message="ok", db_path=path)
            status = read_sync_status(path)
            self.assertTrue(status["ok"])
            self.assertEqual(status["upserted"], 3)
            self.assertIsNotNone(status["finished_at"])


if __name__ == "__main__":
    unittest.main()
