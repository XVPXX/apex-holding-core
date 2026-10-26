"""Sanitização CATMAT + ingestão de PDF do Termo de Referência."""

from __future__ import annotations

import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from src.modules.bidding.analyzer import build_audit_prompt
from src.modules.bidding.market_pricing import (
    _WEB_PRICE_CACHE,
    lookup_web_market_price,
    product_search_query,
    resolve_market_quote,
    sanitize_commercial_query,
)
from src.modules.bidding.pdf_ingest import (
    extract_pdf_text,
    ingest_reference_pdf,
    pick_reference_attachment,
)
from src.modules.bidding.pncp_client import BiddingNotice, PncpAttachment


def _minimal_pdf(text: str) -> bytes:
    """PDF mínimo com uma página de texto (pypdf-readable)."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode(
        "latin-1", errors="replace"
    )
    objects = [
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n",
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n",
        (
            b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n"
        ),
        (
            f"4 0 obj<< /Length {len(stream)} >>stream\n".encode("ascii")
            + stream
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class SanitizeCommercialQueryTests(unittest.TestCase):
    def test_extracts_tipo_commercial_name(self) -> None:
        raw = (
            "TECLADO PARA INFORMATICA - TIPO: KIT TECLADO E MOUSE "
            "SEM FIO MULTIMIDIA ABNT2"
        )
        cleaned = sanitize_commercial_query(raw)
        self.assertEqual(cleaned, "kit teclado e mouse sem fio multimidia abnt2")
        self.assertNotIn("informatica", cleaned)
        self.assertNotIn("tipo", cleaned)

    def test_market_quote_uses_clean_query_not_bureau_head(self) -> None:
        raw = (
            "TECLADO PARA INFORMATICA - TIPO: KIT TECLADO E MOUSE "
            "SEM FIO MULTIMIDIA ABNT2"
        )
        query = product_search_query(raw)
        self.assertIn("kit teclado", query)
        self.assertNotEqual(query.casefold(), "teclado para informatica")
        quote = resolve_market_quote(raw)
        assert quote is not None
        self.assertIsNotNone(quote.unit_price)
        self.assertGreater(quote.unit_price or Decimal("0"), Decimal("0"))
        self.assertIn("kit", quote.query_string)

    def test_webcam_full_hd_not_priced_as_hard_disk(self) -> None:
        raw = "WEBCAM FULL HD 1080P MICROFONE EMBUTIDO PARA VIDEOCONFERENCIA"
        quote = resolve_market_quote(raw)
        assert quote is not None
        # Catálogo de webcam (~220), não HD disco (450).
        self.assertLess(quote.unit_price or Decimal("999"), Decimal("400"))
        self.assertIn("webcam", (quote.query_string or "").casefold())

    def test_pilha_aa_aaa_catalog_prices(self) -> None:
        aa = resolve_market_quote("PILHA ALCALINA AA 1.5V")
        aaa = resolve_market_quote("PILHA ALCALINA AAA 1.5V")
        assert aa is not None and aaa is not None
        self.assertIsNotNone(aa.unit_price)
        self.assertIsNotNone(aaa.unit_price)
        self.assertLess(aa.unit_price or Decimal("99"), Decimal("20"))
        self.assertLess(aaa.unit_price or Decimal("99"), Decimal("20"))
        self.assertIn("pilha", (aa.query_string or "").casefold())
        self.assertIn("pilha", (aaa.query_string or "").casefold())


class WebMarketPricingTests(unittest.TestCase):
    def setUp(self) -> None:
        _WEB_PRICE_CACHE.clear()
        self._prev_key = os.environ.get("SERPER_API_KEY")
        self._prev_web = os.environ.get("APEX_PRICING_WEB")
        os.environ["SERPER_API_KEY"] = "test-serper-key"
        os.environ["APEX_PRICING_WEB"] = "1"

    def tearDown(self) -> None:
        _WEB_PRICE_CACHE.clear()
        if self._prev_key is None:
            os.environ.pop("SERPER_API_KEY", None)
        else:
            os.environ["SERPER_API_KEY"] = self._prev_key
        if self._prev_web is None:
            os.environ.pop("APEX_PRICING_WEB", None)
        else:
            os.environ["APEX_PRICING_WEB"] = self._prev_web

    def test_lookup_web_market_price_from_serper_shopping(self) -> None:
        class _Resp:
            status_code = 200

            def json(self):
                return {
                    "shopping": [
                        {"title": "Kit A", "price": "R$ 159,90"},
                        {"title": "Kit B", "extracted_price": 189.9},
                        {"title": "Kit C", "price": "R$ 199,00"},
                    ]
                }

        with patch(
            "requests.post", return_value=_Resp()
        ) as mocked:
            price, note = lookup_web_market_price("kit teclado e mouse sem fio")
        self.assertIsNotNone(price)
        self.assertGreater(price or Decimal("0"), Decimal("100"))
        self.assertIn("Serper", note)
        mocked.assert_called()
        # Cache hit não reconsulta a API.
        with patch("requests.post") as mocked_again:
            cached, _ = lookup_web_market_price("kit teclado e mouse sem fio")
        self.assertEqual(cached, price)
        mocked_again.assert_not_called()

    def test_resolve_falls_back_to_web_when_catalog_misses(self) -> None:
        class _Resp:
            status_code = 200

            def json(self):
                return {
                    "shopping": [
                        {"title": "Toner XYZ", "price": "R$ 312,00"},
                        {"title": "Toner XYZ 2", "extracted_price": 298.5},
                    ]
                }

        exotic = "CARTUCHO TONER COMPATIVEL MODELO ZX-999 ULTRA RARO APEX"
        with patch("requests.post", return_value=_Resp()):
            quote = resolve_market_quote(exotic)
        assert quote is not None
        self.assertEqual(quote.source, "web")
        self.assertIsNotNone(quote.unit_price)
        self.assertTrue(quote.live_scrape)


class PdfIngestTests(unittest.TestCase):
    def test_pick_prefers_termo_de_referencia(self) -> None:
        attachments = [
            PncpAttachment(
                title="Planilha de preços",
                url="https://pncp.gov.br/x/planilha.xlsx",
                document_type="Planilha",
                sequence=1,
            ),
            PncpAttachment(
                title="Termo de Referência — TR",
                url="https://pncp.gov.br/api/pncp/v1/orgaos/1/compras/2026/1/arquivos/2",
                document_type="Termo de Referência",
                sequence=2,
            ),
            PncpAttachment(
                title="Edital completo",
                url="https://pncp.gov.br/y/edital.pdf",
                document_type="Edital",
                sequence=3,
            ),
        ]
        chosen = pick_reference_attachment(attachments)
        assert chosen is not None
        self.assertIn("Termo", chosen.title)

    def test_extract_pdf_text_reads_content(self) -> None:
        data = _minimal_pdf(
            "Prazo de entrega: 10 dias uteis apos empenho. "
            "Local: Rua das Flores 100, Belo Horizonte/MG."
        )
        text = extract_pdf_text(data)
        self.assertIn("10 dias", text)
        self.assertIn("Belo Horizonte", text)

    def test_ingest_downloads_and_extracts(self) -> None:
        pdf_bytes = _minimal_pdf(
            "Pagamento em 30 dias apos empenho. "
            "Entrega em 10 dias uteis no almoxarifado central."
        )

        class _Session:
            def get(self, url, timeout=None, headers=None, allow_redirects=True):
                class _Resp:
                    status_code = 200
                    content = pdf_bytes

                return _Resp()

        attachments = [
            PncpAttachment(
                title="Termo de Referência",
                url="https://example.test/tr.pdf",
                document_type="TR",
                sequence=1,
            )
        ]
        result = ingest_reference_pdf(attachments, session=_Session())
        self.assertTrue(result.ok)
        self.assertTrue(result.analyzed)
        self.assertIn("10 dias", result.text)
        self.assertGreater(result.char_count, 20)

    def test_audit_prompt_includes_pdf_and_forbids_nao_informado(self) -> None:
        notice = BiddingNotice(
            control_number="00161847000158-1-000005/2026",
            object_text="Aquisição de notebooks",
            estimated_value=Decimal("100000"),
            agency_name="Pref Teste",
            uf="MG",
        )
        prompt = build_audit_prompt(
            notice,
            pdf_text="Prazo de entrega: 10 dias úteis após empenho.\n"
            "Local de entrega: Rua A, 100, BH/MG.\n"
            "Pagamento: 30 dias após ateste.",
            pdf_attachment_title="Termo de Referência",
        )
        self.assertIn("TEXTO DO PDF ANALISADO", prompt)
        self.assertIn("10 dias úteis", prompt)
        self.assertIn("NÃO responda 'não informado no edital'", prompt)


if __name__ == "__main__":
    unittest.main()
