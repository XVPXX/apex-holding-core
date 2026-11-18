"""Testes do adapter e do servidor HTTP do dashboard de licitações."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlencode

from config.settings import SettingsError
from src.core.dashboard_app import create_handler
from src.modules.bidding.dashboard import (
    CATEGORY_CHIP_QUERIES,
    DashboardFilters,
    INTEREST_Q_MACROS,
    PNCP_EMPTY_FILTERS_MSG,
    apply_dashboard_filters,
    build_pncp_text_query,
    classify_offer_kind,
    clear_notice_index,
    default_date_window,
    load_dashboard,
    load_notice_detail,
    matches_modality,
    matches_offer_kind,
    matches_search,
    matches_uf,
    matches_value_range,
    modality_code_for,
    notice_status,
    parse_dashboard_date,
    parse_dashboard_filters,
    remember_notices,
    resolve_dashboard_mode,
    resolve_live_modality_code,
    serialize_notice,
    sort_notices,
)
from src.modules.bidding.db_cache import BiddingDbCache, reset_engines
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BiddingNotice,
    BiddingScan,
    PncpAttachment,
    PncpConnectionError,
    PncpError,
    PncpRateLimitError,
)
from src.modules.bidding.slack_notifier import SlackDispatchResult
from src.modules.bidding.summary import (
    clear_summary_cache,
    summarize_object,
    summarize_object_heuristic,
)
from src.modules.grok_client import GrokCompletion


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=BRASILIA)


def _notice(
    control: str,
    objeto: str,
    *,
    value: str | None = "1000.00",
    close_at: str | None = None,
    open_at: str | None = None,
    agency: str = "Órgão Teste",
    uf: str = "SP",
    modality_name: str = "Pregão - Eletrônico",
) -> BiddingNotice:
    if close_at is None:
        close_at = (date.today() + timedelta(days=24)).isoformat() + "T18:00:00"
    if open_at is None:
        open_at = "2026-10-01T08:00:00"
    return BiddingNotice(
        control_number=control,
        object_text=objeto,
        estimated_value=Decimal(value) if value is not None else None,
        proposal_open_at=_at(open_at),
        proposal_close_at=_at(close_at),
        agency_name=agency,
        uf=uf,
        modality_name=modality_name,
        status_name="Divulgada no PNCP",
    )


class _Pncp:
    def __init__(self, scan: BiddingScan) -> None:
        self.scan = scan
        self.calls: list[tuple] = []
        self.search_calls: list[tuple] = []
        self.buscar_calls: list[tuple] = []

    def consultar_periodo(
        self,
        data_final: str,
        *,
        q: str = "",
        uf: str | None = None,
        tamanho_pagina: int = 10,
        data_inicial: str | None = None,
        max_pages: int | None = None,
        codigo_modalidade: int | None = None,
        codigo_municipio_ibge: int | None = None,
        valor_minimo=None,
        valor_maximo=None,
        registro_preco=None,
        **_kwargs,
    ):
        self.calls.append(
            (
                data_inicial or "",
                data_final,
                tamanho_pagina,
                q,
                uf or "",
                max_pages,
            )
        )
        self.native_calls = getattr(self, "native_calls", [])
        self.native_calls.append(
            {
                "uf": uf or "",
                "q": q,
                "codigo_modalidade": codigo_modalidade,
                "codigo_municipio_ibge": codigo_municipio_ibge,
                "valor_minimo": valor_minimo,
                "valor_maximo": valor_maximo,
                "registro_preco": registro_preco,
                "data_inicial": data_inicial,
                "max_pages": max_pages,
            }
        )
        return self.scan

    def buscar(
        self,
        q: str = "",
        *,
        pagina: int = 1,
        tamanho_pagina: int = 10,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        uf: str | None = None,
        **_kwargs,
    ):
        from src.modules.bidding.pncp_client import BiddingPage

        self.buscar_calls.append(
            (q, data_inicio, data_fim, tamanho_pagina, uf or "", pagina)
        )
        return BiddingPage(
            items=list(self.scan.items),
            page=pagina,
            page_size=tamanho_pagina,
            total_records=len(self.scan.items),
            total_pages=1,
            remaining_pages=0,
            empty=not self.scan.items,
            source=self.scan.source,
        )

    def buscar_periodo(
        self,
        q: str = "",
        *,
        tamanho_pagina: int = 10,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        uf: str | None = None,
        max_pages: int | None = None,
        parallel: bool = False,
        **_kwargs,
    ):
        self.search_calls.append(
            (q, data_inicio, data_fim, tamanho_pagina, uf or "", max_pages, parallel)
        )
        # Compat com asserts em buscar_calls (varredura profunda = portal).
        self.buscar_calls.append(
            (q, data_inicio, data_fim, tamanho_pagina, uf or "", 1)
        )
        return self.scan


class _BrokenPncp:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def consultar_periodo(self, *args, **kwargs):
        self.calls += 1
        raise self.error

    def buscar(self, *args, **kwargs):
        self.calls += 1
        raise self.error

    def buscar_periodo(self, *args, **kwargs):
        self.calls += 1
        raise self.error


class SummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["APEX_SUMMARY_CACHE_DIR"] = self._tmpdir.name
        clear_summary_cache()

    def tearDown(self) -> None:
        clear_summary_cache()
        self._tmpdir.cleanup()
        os.environ.pop("APEX_SUMMARY_CACHE_DIR", None)

    def test_heuristic_qty_products(self) -> None:
        text = (
            "Aquisição de 10 Notebooks e 5 All-in-One para atendimento "
            "das unidades escolares conforme edital anexo"
        )
        summary = summarize_object_heuristic(text)
        self.assertIn("10 Notebooks", summary)
        self.assertIn("5 All-in-One", summary)
        self.assertNotIn("edital", summary.casefold())

    def test_heuristic_without_qty(self) -> None:
        summary = summarize_object_heuristic(
            "Fornecimento de nobreaks e equipamentos de TI para laboratórios"
        )
        self.assertTrue(summary)
        self.assertLessEqual(len(summary), 96)

    def test_summarize_uses_cache(self) -> None:
        first = summarize_object("Aquisição de 3 notebooks", use_grok=False)
        second = summarize_object("Aquisição de 3 notebooks", use_grok=False)
        self.assertEqual(first.text, second.text)
        self.assertTrue(second.cache_hit)
        self.assertEqual(second.source, "cache")

    def test_summarize_grok_when_enabled(self) -> None:
        class _Grok:
            def complete(self, prompt, *, system=None, max_completion_tokens=256):
                return GrokCompletion(
                    id="sum-1",
                    model="grok-4.7",
                    text="Aquisição de 10 Notebooks e 5 All-in-One",
                    raw={"id": "sum-1"},
                )

        result = summarize_object(
            "Texto longo burocrático sobre notebooks e all in one...",
            grok_client=_Grok(),  # type: ignore[arg-type]
            use_grok=True,
            use_cache=False,
        )
        self.assertEqual(result.source, "grok")
        self.assertIn("Notebooks", result.text)

    def test_summarize_falls_back_without_grok(self) -> None:
        from src.modules.grok_client import GrokError

        class _Fail:
            def complete(self, *args, **kwargs):
                raise GrokError("fail")

        result = summarize_object(
            "Aquisição de 2 impressoras multifuncionais",
            grok_client=_Fail(),  # type: ignore[arg-type]
            use_grok=True,
            use_cache=False,
        )
        self.assertEqual(result.source, "heuristic")
        self.assertIn("impressora", result.text.casefold())


class DashboardFilterTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["APEX_SUMMARY_CACHE_DIR"] = self._tmpdir.name
        # PNCP-path unit tests: desliga SQLite local-first (coberto em test_db_cache).
        self._prev_db_disable = os.environ.get("APEX_BIDDING_DB_DISABLE")
        os.environ["APEX_BIDDING_DB_DISABLE"] = "1"

    def tearDown(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir.cleanup()
        os.environ.pop("APEX_SUMMARY_CACHE_DIR", None)
        if self._prev_db_disable is None:
            os.environ.pop("APEX_BIDDING_DB_DISABLE", None)
        else:
            os.environ["APEX_BIDDING_DB_DISABLE"] = self._prev_db_disable

    def test_notice_status_and_search(self) -> None:
        active = _notice("A1", "Aquisição de notebooks")
        closed = _notice("C1", "Notebook", close_at="2026-09-01T10:00:00")
        today = datetime(2026, 10, 22).date()
        self.assertEqual(notice_status(active, today=today), "active")
        self.assertEqual(notice_status(closed, today=today), "closed")
        self.assertTrue(matches_search(active, "NOTEBOOK"))
        self.assertTrue(matches_search(active, "órgão"))
        self.assertFalse(matches_search(active, "impressora"))

    def test_matches_uf(self) -> None:
        notice = _notice("x", "Notebook", uf="RJ")
        self.assertTrue(matches_uf(notice, ""))
        self.assertTrue(matches_uf(notice, "rj"))
        self.assertFalse(matches_uf(notice, "SP"))

    def test_apply_filters_status_search_uf_and_it_scope(self) -> None:
        notices = [
            _notice("nb", "Aquisição de notebooks"),
            _notice("old", "Notebook", close_at="2026-09-01T10:00:00"),
            _notice("chair", "Cadeiras de escritório"),
            _notice("sp", "Computadores para escola", agency="Pref. Campinas", uf="SP"),
            _notice("rj", "Computadores para escola", agency="Pref. Niterói", uf="RJ"),
        ]
        filters = DashboardFilters(
            data_inicial="20261001",
            data_final="20261022",
            search="campinas",
            status="active",
            uf="SP",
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

    def test_parse_filters_uf(self) -> None:
        filters = parse_dashboard_filters(
            data_inicial="20261001",
            data_final="20261022",
            uf="mg",
        )
        self.assertEqual(filters.uf, "MG")

    def test_agnostic_q_is_user_term_only(self) -> None:
        """Busca agnóstica: `q` = termo digitado; interesses NÃO expandem macros."""
        q_ti, terms_ti = build_pncp_text_query(("tecnologia",), "")
        self.assertEqual(q_ti, "")
        self.assertEqual(terms_ti, ())
        self.assertEqual(INTEREST_Q_MACROS, {})

        q_user, terms_user = build_pncp_text_query(("tecnologia",), "memória")
        self.assertEqual(q_user, "memoria")
        self.assertEqual(terms_user, ("memoria",))
        self.assertEqual(
            PNCP_EMPTY_FILTERS_MSG,
            "Nenhum edital encontrado no PNCP para os filtros selecionados",
        )

    def test_semantic_category_tags_post_fetch(self) -> None:
        """Tags dinâmicas após o retorno — não filtram a busca nativa."""
        from src.modules.bidding.semantic_tags import classify_notice_semantics

        ti = BiddingNotice(
            control_number="TI",
            object_text="Aquisição de notebooks e monitores",
            uf="MG",
            status_name="Recebendo proposta",
        )
        conc = BiddingNotice(
            control_number="CONC",
            object_text="Concessão onerosa de espaço físico para lanchonete",
            uf="MG",
            status_name="Recebendo proposta",
        )
        filters = parse_dashboard_filters(data_inicial="", data_final="")
        selected = apply_dashboard_filters(
            [ti, conc],
            filters,
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(
            {item.control_number for item in selected},
            {"TI", "CONC"},
        )
        self.assertEqual(classify_notice_semantics(ti)["category_tag"], "Tecnologia")
        self.assertEqual(
            classify_notice_semantics(conc)["category_tag"], "Locação/Imóvel"
        )
        self.assertTrue(classify_notice_semantics(conc)["skip_goods_cogs"])

    def test_uf_only_lists_without_interest_macros(self) -> None:
        """Sem termo: /proposta nativo; interesses não injetam `q`."""
        from src.modules.bidding.pncp_client import LIVE_PROPOSTA_MAX_PAGES

        notices = [
            _notice(
                "CONC-1",
                "Concessão onerosa de espaço físico para loja de informática",
                uf="MG",
            ),
            _notice("NB-1", "Aquisição de notebooks", uf="MG"),
        ]
        pncp = _Pncp(BiddingScan(items=notices, pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                uf="MG",
                interests=("tecnologia",),
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        # Agnóstico: interesses não descartam concessão na listagem.
        self.assertEqual(result.matched, 2)
        self.assertEqual(pncp.buscar_calls, [])
        self.assertEqual(pncp.calls[0][4], "MG")
        self.assertEqual(pncp.calls[0][5], LIVE_PROPOSTA_MAX_PAGES)
        tags = {row.control_number: row.category_tag for row in result.items}
        self.assertEqual(tags["CONC-1"], "Locação/Imóvel")
        self.assertEqual(tags["NB-1"], "Tecnologia")

    def test_capital_cap_sends_valor_maximo_to_pncp(self) -> None:
        """Teto de capital → `valorMaximo` nativo no PNCP (não short-circuit SQLite)."""
        import tempfile
        from pathlib import Path

        from src.modules.bidding.db_cache import BiddingDbCache, reset_engines
        from src.modules.bidding.pncp_client import LIVE_PROPOSTA_MAX_PAGES

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cap.sqlite3"
            reset_engines()
            cache = BiddingDbCache(db_path=db_path)
            cache.upsert_notices(
                [
                    _notice(
                        "TI-HIGH",
                        "Aquisição de notebooks e equipamentos de informática",
                        uf="MG",
                        value="145000.00",
                    ),
                    _notice(
                        "LED-LOW",
                        "Luminária pública LED 100W",
                        uf="MG",
                        value="14693.00",
                    ),
                ]
            )
            pncp = _Pncp(BiddingScan(items=[], pages_read=0))
            result = load_dashboard(
                DashboardFilters(
                    data_inicial="",
                    data_final="",
                    status="active",
                    uf="MG",
                    max_value=Decimal("20000"),
                ),
                pncp_client=pncp,  # type: ignore[arg-type]
                db_cache=cache,
                today=datetime(2026, 10, 22).date(),
                mode="live",
                force_live=True,
            )
            self.assertEqual(result.matched, 0)
            self.assertTrue(result.live_fetch)
            self.assertIn("Nenhum edital encontrado no PNCP", result.filter_empty_reason or "")
            self.assertIsNone(result.fallback_reason)
            # Sem termo → /proposta com valorMaximo nativo (não portal).
            self.assertEqual(pncp.buscar_calls, [])
            self.assertTrue(pncp.calls)
            self.assertEqual(pncp.calls[0][4], "MG")
            self.assertEqual(pncp.calls[0][5], LIVE_PROPOSTA_MAX_PAGES)
            native = pncp.native_calls[0]
            self.assertEqual(native["valor_maximo"], Decimal("20000"))
            self.assertEqual(native["uf"], "MG")
            reset_engines()

    def test_parse_dashboard_date_accepts_br_and_ymd(self) -> None:
        self.assertEqual(parse_dashboard_date(""), "")
        self.assertEqual(parse_dashboard_date("20261022"), "20261022")
        self.assertEqual(parse_dashboard_date("22/10/2026"), "20261022")
        self.assertEqual(parse_dashboard_date("1/2/2026"), "20260201")
        filters = parse_dashboard_filters(
            data_inicial="01/10/2026",
            data_final="22/10/2026",
            search="  SSD ",
        )
        self.assertEqual(filters.data_inicial, "20261001")
        self.assertEqual(filters.data_final, "20261022")
        self.assertEqual(filters.search, "ssd")
        with self.assertRaises(PncpError):
            parse_dashboard_date("2026-13-99")

    def test_secondary_date_and_value_filters_in_memory(self) -> None:
        """Datas/valores filtrados em memória — não dependem do HTTP PNCP."""
        notices = [
            _notice(
                "in",
                "SSD",
                value="5000.00",
                open_at="2026-10-05T08:00:00",
                close_at="2026-10-20T18:00:00",
            ),
            _notice(
                "out-date",
                "SSD",
                value="5000.00",
                open_at="2026-11-01T08:00:00",
                close_at="2026-11-20T18:00:00",
            ),
            _notice(
                "out-value",
                "SSD",
                value="50.00",
                open_at="2026-10-05T08:00:00",
                close_at="2026-10-20T18:00:00",
            ),
        ]
        filters = DashboardFilters(
            data_inicial="20261001",
            data_final="20261022",
            status="all",
            it_only=False,
            min_value=Decimal("1000"),
        )
        selected = apply_dashboard_filters(notices, filters)
        self.assertEqual([n.control_number for n in selected], ["in"])

    def test_classify_offer_kind_credenciamento_fornecimento_is_produto(self) -> None:
        """Credenciamento NÃO força serviço — fornecimento/Material conta como produto."""
        cred_fornec = _notice(
            "cred-kit",
            "CREDENCIAMENTO DE EMPRESAS PARA FORNECIMENTO DE KITS ESCOLARES",
            modality_name="Credenciamento",
        )
        cred_serv = _notice(
            "cred-serv",
            "Prestação de serviços especializados de instalação e manutenção",
            modality_name="Credenciamento",
        )
        pregao_aq = _notice(
            "pregao-aq",
            "Aquisição de equipamentos de informática",
            modality_name="Pregão - Eletrônico",
        )
        self.assertEqual(classify_offer_kind(cred_fornec), "produto")
        self.assertEqual(classify_offer_kind(cred_serv), "servico")
        self.assertEqual(classify_offer_kind(pregao_aq), "produto")
        self.assertTrue(matches_offer_kind(cred_fornec, "produto"))
        self.assertFalse(matches_offer_kind(cred_serv, "produto"))

    def test_modality_filter_and_live_bias(self) -> None:
        pregao = _notice("p1", "Aquisição de notebooks", modality_name="Pregão - Eletrônico")
        cred = _notice("c1", "Credenciamento de clínicas", modality_name="Credenciamento")
        self.assertTrue(matches_modality(pregao, "pregao_eletronico"))
        self.assertFalse(matches_modality(cred, "pregao_eletronico"))
        self.assertEqual(modality_code_for("pregao_eletronico"), 6)
        self.assertEqual(modality_code_for("12"), 12)
        filters = parse_dashboard_filters(
            data_inicial="",
            data_final="",
            offer_kind="produto",
            modality="all",
        )
        self.assertEqual(filters.offer_kind, "produto")
        self.assertEqual(resolve_live_modality_code(filters), 6)
        filters_mod = parse_dashboard_filters(
            data_inicial="",
            data_final="",
            modality="credenciamento",
        )
        self.assertEqual(filters_mod.modality, "credenciamento")
        self.assertEqual(resolve_live_modality_code(filters_mod), 12)
        selected = apply_dashboard_filters(
            [pregao, cred],
            DashboardFilters(
                data_inicial="",
                data_final="",
                status="active",
                modality="pregao_eletronico",
            ),
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual([n.control_number for n in selected], ["p1"])

    def test_parse_filters_value_and_sort(self) -> None:
        filters = parse_dashboard_filters(
            data_inicial="20261001",
            data_final="20261022",
            min_value="1.000,50",
            max_value="50000",
            sort="value_desc",
        )
        self.assertEqual(filters.min_value, Decimal("1000.50"))
        self.assertEqual(filters.max_value, Decimal("50000"))
        self.assertEqual(filters.sort, "value_desc")

    def test_parse_filters_rejects_bad_sort_and_range(self) -> None:
        with self.assertRaises(PncpError):
            parse_dashboard_filters(
                data_inicial="20261001",
                data_final="20261022",
                sort="random",
            )
        with self.assertRaises(PncpError):
            parse_dashboard_filters(
                data_inicial="20261001",
                data_final="20261022",
                min_value="100",
                max_value="50",
            )

    def test_matches_value_range_and_sort(self) -> None:
        low = _notice("L", "Notebook", value="1000.00", close_at="2026-10-28T18:00:00")
        mid = _notice("M", "Notebook", value="5000.00", close_at="2026-10-25T18:00:00")
        high = _notice("H", "Notebook", value="9000.00", close_at="2026-10-30T18:00:00")
        bare = _notice("B", "Notebook", value=None)
        self.assertTrue(matches_value_range(mid, min_value=Decimal("2000"), max_value=Decimal("8000")))
        self.assertFalse(matches_value_range(low, min_value=Decimal("2000")))
        self.assertFalse(matches_value_range(bare, min_value=Decimal("1")))
        by_close = sort_notices([high, low, mid], "close_asc")
        self.assertEqual([n.control_number for n in by_close], ["M", "L", "H"])
        by_value = sort_notices([low, mid, high, bare], "value_desc")
        self.assertEqual([n.control_number for n in by_value], ["H", "M", "L", "B"])

    def test_apply_filters_value_range(self) -> None:
        notices = [
            _notice("cheap", "Aquisição de notebooks", value="500.00"),
            _notice("mid", "Aquisição de notebooks", value="5000.00"),
            _notice("rich", "Aquisição de notebooks", value="50000.00"),
        ]
        filters = DashboardFilters(
            data_inicial="20261001",
            data_final="20261022",
            status="active",
            it_only=True,
            min_value=Decimal("1000"),
            max_value=Decimal("10000"),
        )
        selected = apply_dashboard_filters(
            notices,
            filters,
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual([item.control_number for item in selected], ["mid"])

    def test_load_dashboard_sorts_by_value(self) -> None:
        notices = [
            _notice("A", "Aquisição de notebooks", value="1000.00"),
            _notice("B", "Aquisição de notebooks", value="9000.00"),
            _notice("C", "Aquisição de notebooks", value="4000.00"),
        ]
        pncp = _Pncp(BiddingScan(items=notices, pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                it_only=True,
                sort="value_desc",
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(
            [row.control_number for row in result.items],
            ["B", "C", "A"],
        )

    def test_serialize_uses_executive_summary_not_raw_object(self) -> None:
        notice = _notice(
            "PNCP-1",
            "Aquisição de 10 Notebooks e 5 All-in-One para escolas municipais conforme edital",
            value="2500.5",
        )
        row = serialize_notice(notice, today=datetime(2026, 10, 22).date())
        self.assertEqual(row.status, "active")
        self.assertEqual(row.estimated_value, "2500.50")
        self.assertIn("10 Notebooks", row.executive_summary)
        self.assertFalse(hasattr(row, "object_text") and getattr(row, "object_text", None))
        self.assertTrue(row.detail_path.startswith("/bidding/"))
        dumped = row.model_dump()
        self.assertNotIn("object_text", dumped)
        self.assertIn("executive_summary", dumped)

    def test_serialize_adds_low_logistics_badge_for_muriae(self) -> None:
        notice = BiddingNotice(
            control_number="PNCP-MUR",
            object_text="Aquisição de SSD",
            estimated_value=Decimal("10000.00"),
            proposal_open_at=_at("2026-10-01T08:00:00"),
            proposal_close_at=_at("2026-10-30T18:00:00"),
            agency_name="Prefeitura Municipal de Muriaé",
            uf="MG",
            municipality="Muriaé",
            modality_name="Pregão",
            status_name="Divulgada no PNCP",
        )
        row = serialize_notice(notice, today=datetime(2026, 10, 22).date())
        self.assertTrue(row.low_logistics_cost)
        self.assertEqual(row.logistics_badge, "Baixo Custo Logístico")
        self.assertEqual(row.municipality, "Muriaé")
        self.assertIsNotNone(row.distance_km)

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
        self.assertTrue(result.items[0].executive_summary)
        self.assertEqual(result.metrics.active, 1)
        from src.modules.bidding.pncp_client import LIVE_PROPOSTA_MAX_PAGES

        self.assertEqual(
            pncp.calls,
            [("20261001", "20261022", 10, "", "", LIVE_PROPOSTA_MAX_PAGES)],
        )
        self.assertEqual(pncp.search_calls, [])

    def test_load_dashboard_filters_by_uf(self) -> None:
        from src.modules.bidding.pncp_client import LIVE_PROPOSTA_MAX_PAGES

        notices = [
            _notice("SP-1", "Aquisição de notebooks", uf="SP"),
            _notice("RJ-1", "Aquisição de notebooks", uf="RJ"),
        ]
        pncp = _Pncp(BiddingScan(items=notices, pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                uf="RJ",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(result.matched, 1)
        self.assertEqual(result.items[0].control_number, "RJ-1")
        # UF-only → proposta HTTP; o mock ainda devolve o pool completo (filtro local).
        self.assertEqual(pncp.search_calls, [])
        self.assertEqual(
            pncp.calls,
            [("20261001", "20261022", 10, "", "RJ", LIVE_PROPOSTA_MAX_PAGES)],
        )
        self.assertIn("SP", result.available_ufs)
        self.assertIn("RJ", result.available_ufs)

    def test_load_dashboard_uses_portal_term_search_when_query_present(self) -> None:
        """Termo → `/api/search/?q=` paralelo (OpenAPI: /proposta não tem `q`)."""
        from src.modules.bidding.pncp_client import LIVE_SEARCH_MAX_PAGES, LIVE_SEARCH_PAGE_SIZE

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
            prefer_sqlite=False,
        )
        self.assertEqual(result.matched, 1)
        self.assertEqual(pncp.buscar_calls[0][0], "notebook")
        self.assertEqual(pncp.calls, [])
        self.assertEqual(
            pncp.search_calls[0],
            ("notebook", None, None, LIVE_SEARCH_PAGE_SIZE, "", LIVE_SEARCH_MAX_PAGES, True),
        )

    def test_load_dashboard_uf_only_uses_proposta_pagination(self) -> None:
        """UF sem keyword → `/contratacoes/proposta` 1 página live (não portal search)."""
        from src.modules.bidding.pncp_client import LIVE_PROPOSTA_MAX_PAGES

        notices = [
            _notice("MG-1", "Aquisição de notebooks", uf="MG", value="10000.00"),
            _notice("MG-2", "Aquisição de computadores", uf="MG", value="20000.00"),
            _notice("MG-3", "Aquisição de impressoras", uf="MG", value="30000.00"),
        ]
        pncp = _Pncp(
            BiddingScan(items=notices, pages_read=1, truncated=True, total_records=40)
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                status="active",
                uf="MG",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
        )
        self.assertEqual(pncp.search_calls, [])
        self.assertEqual(
            pncp.calls,
            [("20261001", "20261022", 10, "", "MG", LIVE_PROPOSTA_MAX_PAGES)],
        )
        self.assertEqual(result.matched, 3)
        self.assertEqual(result.pages_read, 1)
        self.assertEqual(result.metrics.matched, 3)
        self.assertEqual(result.metrics.active, 3)
        self.assertEqual(result.metrics.total_estimated_value, "60000.00")

    def test_metrics_reflect_portal_term_query_volume(self) -> None:
        """Cards no topo refletem o volume retornado pelo portal `q`."""
        notices = [
            _notice(f"MG-{i}", "Aquisição de notebooks", uf="MG", value="1000.00")
            for i in range(1, 16)
        ]
        pncp = _Pncp(
            BiddingScan(items=notices, pages_read=1, truncated=False, total_records=15)
        )
        result = load_dashboard(
            DashboardFilters(
                data_inicial="20261001",
                data_final="20261022",
                search="notebook",
                status="active",
                uf="MG",
                it_only=True,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.metrics.matched, 15)
        self.assertEqual(result.metrics.active, 15)
        self.assertEqual(result.matched, 15)
        self.assertEqual(result.scanned, 15)
        self.assertEqual(pncp.buscar_calls[0][0], "notebook")
        self.assertEqual(pncp.buscar_calls[0][4], "MG")
        self.assertEqual(pncp.calls, [])
        self.assertTrue(pncp.search_calls[0][-1])  # parallel=True

    def test_default_date_window(self) -> None:
        # UI/API: ambas as datas vazias (sem inventar +60d).
        start, end = default_date_window(today=datetime(2026, 10, 22).date())
        self.assertEqual(start, "")
        self.assertEqual(end, "")

    def test_empty_dates_skip_in_memory_date_filter(self) -> None:
        """Datas vazias → sem overlaps_window; resultados de termo passam inteiros."""
        from src.modules.bidding.dashboard import optional_date_window

        self.assertIsNone(optional_date_window("", ""))
        self.assertIsNone(optional_date_window("  ", ""))
        # Fora da janela “hoje+60d” antiga — ainda deve passar sem datas preenchidas.
        far = _notice(
            "far-hd",
            "Aquisição de HD externo",
            open_at="2027-06-01T08:00:00",
            close_at="2027-06-30T18:00:00",
        )
        near = _notice(
            "near-ssd",
            "Aquisição de SSD NVMe",
            open_at="2026-10-05T08:00:00",
            close_at="2026-10-20T18:00:00",
        )
        notebook = _notice("nb", "notebook corporativo")
        impressora = _notice("imp", "impressora laser")
        filters = DashboardFilters(
            data_inicial="",
            data_final="",
            search="hd",
            status="all",
            it_only=False,
        )
        selected = apply_dashboard_filters(
            [far, near, notebook, impressora],
            filters,
            today=datetime(2026, 10, 22).date(),
            local_search=False,
        )
        self.assertEqual(
            {n.control_number for n in selected},
            {"far-hd", "near-ssd", "nb", "imp"},
        )

    def test_explicit_dates_still_filter_in_memory(self) -> None:
        in_window = _notice(
            "in",
            "SSD",
            open_at="2026-10-05T08:00:00",
            close_at="2026-10-20T18:00:00",
        )
        out_window = _notice(
            "out",
            "SSD",
            open_at="2027-06-01T08:00:00",
            close_at="2027-06-30T18:00:00",
        )
        filters = DashboardFilters(
            data_inicial="20261001",
            data_final="20261022",
            status="all",
            it_only=False,
        )
        selected = apply_dashboard_filters([in_window, out_window], filters)
        self.assertEqual([n.control_number for n in selected], ["in"])

    def test_term_search_empty_dates_passthrough(self) -> None:
        """Busca portal q=hd com datas vazias: API results não são cortados por data."""
        items = [
            _notice(
                "hd-far",
                "HD 2TB",
                open_at="2028-01-01T08:00:00",
                close_at="2028-01-31T18:00:00",
            ),
            _notice("hd-near", "HD externo USB"),
        ]
        pncp = _Pncp(BiddingScan(items=items, pages_read=1))
        result = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="hd",
                status="all",
                it_only=False,
            ),
            pncp_client=pncp,  # type: ignore[arg-type]
            today=datetime(2026, 10, 22).date(),
            mode="live",
            prefer_sqlite=False,
        )
        self.assertEqual(result.matched, 2)
        self.assertEqual(
            {row.control_number for row in result.items},
            {"hd-far", "hd-near"},
        )
        self.assertEqual(pncp.buscar_calls[0][0], "hd")
        self.assertEqual(pncp.calls, [])
        self.assertTrue(pncp.search_calls[0][-1])  # parallel=True

    def test_parse_filters_defaults_multisector_empty_start(self) -> None:
        filters = parse_dashboard_filters(
            data_inicial="",
            data_final="20261022",
        )
        self.assertEqual(filters.data_inicial, "")
        self.assertFalse(filters.it_only)
        filters_off = parse_dashboard_filters(
            data_inicial="",
            data_final="20261022",
            it_only="0",
        )
        self.assertFalse(filters_off.it_only)
        filters_on = parse_dashboard_filters(
            data_inicial="20261001",
            data_final="20261022",
            it_only="1",
        )
        self.assertTrue(filters_on.it_only)

    def test_apply_filters_without_it_only_keeps_all_sectors(self) -> None:
        notices = [
            _notice("nb", "Aquisição de notebooks"),
            _notice("chair", "Cadeiras de escritório"),
            _notice("obra", "Obra de reforma predial"),
        ]
        filters = DashboardFilters(
            data_inicial="",
            data_final="20261022",
            status="active",
            it_only=False,
        )
        selected = apply_dashboard_filters(
            notices,
            filters,
            today=datetime(2026, 10, 22).date(),
        )
        self.assertEqual(
            {item.control_number for item in selected},
            {"nb", "chair", "obra"},
        )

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

    def test_auto_and_live_do_not_fallback_to_sim_on_pncp_failure(self) -> None:
        """live/auto: falha PNCP → soft SQLite/vazio — nunca SIM-*."""
        broken = _BrokenPncp(PncpRateLimitError("PNCP limitou a taxa", retry_after=2.0))
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "empty.sqlite3"
            empty = BiddingDbCache(db_path)
            for mode in ("auto", "live"):
                with self.subTest(mode=mode):
                    result = load_dashboard(
                        DashboardFilters(
                            data_inicial="20261001",
                            data_final="20261022",
                            status="active",
                            it_only=True,
                        ),
                        pncp_client=broken,  # type: ignore[arg-type]
                        today=datetime(2026, 10, 22).date(),
                        mode=mode,
                        db_cache=empty,
                    )
                    self.assertNotEqual(result.source, "sim")
                    self.assertTrue(result.fallback_reason)
                    self.assertEqual(result.matched, 0)
                    self.assertTrue(
                        all(
                            not row.control_number.startswith("SIM-")
                            for row in result.items
                        )
                    )
            reset_engines()
        self.assertEqual(broken.calls, 2)

    def test_live_mode_soft_sqlite_on_connection_error(self) -> None:
        """Falha de conexão → lista vazia com aviso (sem raise / sem SIM)."""
        broken = _BrokenPncp(PncpConnectionError("offline"))
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "empty.sqlite3"
            empty = BiddingDbCache(db_path)
            result = load_dashboard(
                DashboardFilters(
                    data_inicial="20261001",
                    data_final="20261022",
                ),
                pncp_client=broken,  # type: ignore[arg-type]
                mode="live",
                db_cache=empty,
            )
            reset_engines()
        self.assertEqual(result.source, "sqlite")
        self.assertEqual(result.matched, 0)
        self.assertTrue(result.fallback_reason)
        self.assertTrue(result.live_fetch)

    def test_resolve_mode_defaults_to_live(self) -> None:
        previous = os.environ.get("APEX_PNCP_SIMULATE")
        mode_prev = os.environ.get("APEX_PNCP_MODE")
        try:
            os.environ.pop("APEX_PNCP_MODE", None)
            os.environ.pop("APEX_PNCP_SIMULATE", None)
            self.assertEqual(resolve_dashboard_mode(), "live")
        finally:
            if previous is None:
                os.environ.pop("APEX_PNCP_SIMULATE", None)
            else:
                os.environ["APEX_PNCP_SIMULATE"] = previous
            if mode_prev is None:
                os.environ.pop("APEX_PNCP_MODE", None)
            else:
                os.environ["APEX_PNCP_MODE"] = mode_prev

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

    def test_load_notice_detail_from_index_and_sim(self) -> None:
        notice = _notice("DET-1", "Aquisição de 4 notebooks", uf="MG")
        remember_notices([notice])
        detail = load_notice_detail("DET-1", mode="sim")
        self.assertEqual(detail.control_number, "DET-1")
        self.assertIn("notebook", detail.object_text.casefold())
        self.assertTrue(detail.executive_summary)

        sim = load_notice_detail("SIM-PNCP-001", mode="sim")
        self.assertEqual(sim.control_number, "SIM-PNCP-001")
        self.assertEqual(sim.source, "sim")

    def test_load_notice_detail_missing(self) -> None:
        with self.assertRaises(PncpError):
            load_notice_detail("NO-SUCH", mode="sim")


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
    def setUp(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir = tempfile.TemporaryDirectory()
        os.environ["APEX_SUMMARY_CACHE_DIR"] = self._tmpdir.name
        self._prev_db_disable = os.environ.get("APEX_BIDDING_DB_DISABLE")
        os.environ["APEX_BIDDING_DB_DISABLE"] = "1"

    def tearDown(self) -> None:
        clear_notice_index()
        clear_summary_cache()
        self._tmpdir.cleanup()
        os.environ.pop("APEX_SUMMARY_CACHE_DIR", None)
        if self._prev_db_disable is None:
            os.environ.pop("APEX_BIDDING_DB_DISABLE", None)
        else:
            os.environ["APEX_BIDDING_DB_DISABLE"] = self._prev_db_disable

    def _request(
        self,
        path: str,
        pncp: _Pncp | None = None,
        *,
        method: str = "GET",
        body: dict | None = None,
        grok_factory=None,
        slack_dispatcher=None,
        mode: str | None = None,
        raw: bool = False,
    ) -> tuple[int, dict | bytes, list[tuple[str, str]]]:
        handler_cls = create_handler(
            pncp,  # type: ignore[arg-type]
            mode=mode,  # type: ignore[arg-type]
            grok_factory=grok_factory,
            slack_dispatcher=slack_dispatcher,
        )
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
        elif method == "PATCH":
            handler.do_PATCH()
        elif method == "DELETE":
            handler.do_DELETE()
        else:
            handler.do_GET()
        payload = handler.wfile.getvalue()
        if raw:
            return status_holder["code"], payload, headers
        return status_holder["code"], json.loads(payload.decode("utf-8")), headers

    def test_health_endpoint(self) -> None:
        status, payload, _ = self._request("/api/health")
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload["ok"])
        self.assertIn("pncp_mode", payload)

    def test_list_page_serves_html(self) -> None:
        status, body, headers = self._request("/", raw=True)
        self.assertEqual(status, 200)
        assert isinstance(body, bytes)
        html = body.decode("utf-8")
        self.assertIn("Apex Holding", html)
        # Home = Dashboard / Visão geral; Radar de Oportunidades vive na nav + view-radar.
        self.assertIn("Dashboard", html)
        self.assertIn("Visão geral", html)
        self.assertIn('data-view="home"', html)
        self.assertIn('id="view-home"', html)
        self.assertIn('id="view-radar"', html)
        self.assertIn('id="nav-home"', html)
        self.assertIn('class="nav-item is-active"', html)
        self.assertNotIn("Apex Bidding Intelligence", html)
        self.assertIn("metric-matched", html)
        self.assertIn("radar-metrics-top", html)
        self.assertIn("Buscar no PNCP", html)
        self.assertIn("Atualizar feed do cache", html)
        self.assertIn("radar-search-actions", html)
        self.assertIn('data-feed-mode="cache"', html)
        self.assertIn("radar-refresh-feed", html)
        self.assertIn("search-chips", html)
        self.assertNotIn("Dashboard vazio", html)
        self.assertNotIn("Dashboard Vazio", html)
        self.assertIn("sidebar", html)
        self.assertIn("sidebar-toggle", html)
        self.assertIn("Radar de Oportunidades", html)
        self.assertIn("municipality", html)
        self.assertIn("muni-combo", html)
        self.assertIn("municipality-suggest", html)
        self.assertIn("Encerrando hoje / amanhã", html)
        self.assertIn("Margens auditadas (Grok)", html)
        self.assertIn("Propostas pendentes", html)
        self.assertIn("envie ao Pipeline", html)
        self.assertIn("favorites-empty", html)
        self.assertIn("Ir ao Radar de Oportunidades", html)
        self.assertIn("capital-chips", html)
        self.assertIn("home-prefs", html)
        self.assertIn("radar-cards", html)
        self.assertIn("home-analytics", html)
        self.assertIn("home-exec-grid", html)
        self.assertNotIn("home-kpis", html)
        self.assertNotIn("home-shortcuts", html)
        self.assertIn('type="text"', html)
        self.assertNotIn("municipality-datalist", html)
        self.assertIn("home-uf", html)
        self.assertIn("radar-prefs-compact", html)
        self.assertIn("radar-primary-bar", html)
        self.assertIn("radar-more-filters", html)
        self.assertIn("registro_preco", html)
        self.assertIn("radar-filters-more", html)
        self.assertIn('id="max_value" type="hidden"', html)
        self.assertIn('id="hero-search"', html)
        self.assertIn("Minhas Favoritas", html)
        self.assertIn("Pipeline de Pregões", html)
        self.assertIn("Configurações &amp; Agentes", html)
        self.assertIn("Connect / Configure no Slack", html)
        self.assertIn("api.slack.com/apps", html)
        self.assertIn("alert-rules-form", html)
        self.assertIn("kanban-board", html)
        self.assertIn("Oportunidades", html)
        self.assertIn("Análise de Edital", html)
        self.assertIn("Em Cotação", html)
        self.assertIn("Proposta Enviada", html)
        self.assertIn("Vencidas / Ganhas", html)
        self.assertIn("Enviadas das Favoritas", html)
        self.assertIn('data-stage="oportunidades"', html)
        self.assertIn('data-stage="analise_edital"', html)
        self.assertIn("Sua carteira", html)
        self.assertIn("Painel analítico", html)
        self.assertIn("Feed do cache", html)
        css_path = Path(__file__).resolve().parents[1] / "src/core/static/dashboard.css"
        self.assertIn("opp-card", css_path.read_text(encoding="utf-8"))
        self.assertIn('placeholder="Cidade', html)
        self.assertIn("muni-status", html)
        self.assertIn("max_value_visible", html)
        self.assertIn("radar-value-row", html)
        self.assertIn("uf-suggest", html)
        self.assertIn("interest-chips", html)
        self.assertNotIn("Município (ex.: Muriaé)", html)
        self.assertNotIn("Top Licitações do Dia com Maior Valor", html)
        self.assertIn("col-logistics", html)
        self.assertNotIn("Identificada", html)
        self.assertIn("min_value", html)
        self.assertIn("data_inicial", html)
        self.assertIn('data-interest="none"', html)
        self.assertIn("offer-kind-chips", html)
        self.assertIn('data-kind="produto"', html)
        self.assertIn('data-kind="servico"', html)
        self.assertIn('value="close_desc"', html)
        self.assertIn('value="value_asc"', html)
        self.assertIn("favorites_only", html)
        self.assertNotIn("Somente TI", html)
        self.assertNotIn('id="it_only"', html)
        self.assertNotIn("debug-logs", html)
        # Busca agnóstica: filtros nativos no drawer; interesses estáticos fora do header.
        self.assertIn("Mais Filtros", html)
        self.assertIn("modality-chips", html)
        self.assertIn('data-modality="pregao_eletronico"', html)
        self.assertIn("max_value_visible", html)
        self.assertNotIn(">TI</button>", html)
        self.assertNotIn('data-interest="tecnologia"', html)
        # Chaves legadas ainda existem no backend (cache), sem macros de `q`.
        self.assertEqual(CATEGORY_CHIP_QUERIES["Tecnologia & TI"], "tecnologia")
        self.assertEqual(CATEGORY_CHIP_QUERIES["Obras & Engenharia"], "obra")
        self.assertEqual(CATEGORY_CHIP_QUERIES["Veículos & Autopeças"], "veiculo")
        self.assertEqual(CATEGORY_CHIP_QUERIES["Saúde & Insumos"], "saude")
        self.assertEqual(CATEGORY_CHIP_QUERIES["Serviços Gerais"], "servicos")
        self.assertNotIn("tecnologia informática notebook", html)
        self.assertNotIn("obras engenharia construção", html)
        # 27 UFs explícitas no <select id="uf">
        for uf in (
            "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
            "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
            "SP", "SE", "TO",
        ):
            self.assertIn(f'value="{uf}"', html)
        ctype = dict(headers).get("Content-Type", "")
        self.assertIn("text/html", ctype)

    def test_list_page_debug_badge_opt_in(self) -> None:
        previous = os.environ.get("APEX_DASHBOARD_DEBUG")
        try:
            os.environ["APEX_DASHBOARD_DEBUG"] = "1"
            status, body, _ = self._request("/", raw=True)
            self.assertEqual(status, 200)
            assert isinstance(body, bytes)
            self.assertIn('class="view-list debug-logs"', body.decode("utf-8"))
        finally:
            if previous is None:
                os.environ.pop("APEX_DASHBOARD_DEBUG", None)
            else:
                os.environ["APEX_DASHBOARD_DEBUG"] = previous

    def test_list_js_has_clean_initial_load(self) -> None:
        status, body, _ = self._request("/static/dashboard.js", raw=True)
        self.assertEqual(status, 200)
        assert isinstance(body, bytes)
        js = body.decode("utf-8")
        self.assertIn("showIdleState()", js)
        self.assertIn("apex.dashboard.favorites", js)
        self.assertIn("apex.dashboard.pipeline", js)
        self.assertNotIn("DEFAULT_END_HORIZON_DAYS", js)
        self.assertNotIn("defaultEndYmd", js)
        self.assertIn("setView(", js)
        self.assertIn('setView("home")', js)
        self.assertIn("renderPipeline", js)
        self.assertIn("BRAZIL_UFS", js)
        self.assertIn("oportunidades", js)
        self.assertIn("analise_edital", js)
        self.assertIn("em_cotacao", js)
        self.assertIn("proposta_enviada", js)
        self.assertIn("vencidas_ganhas", js)
        self.assertIn("INTERESTS_KEY", js)
        self.assertIn("markPropostaEnviada", js)
        self.assertIn("uf-suggest", js)
        self.assertIn("gold-interactive", js)
        self.assertIn("renderMetrics(payload)", js)
        self.assertIn("low_logistics_cost", js)
        self.assertIn("draggable", js)
        self.assertIn("sidebar-collapsed", js)
        self.assertIn("loadHomeOverview", js)
        self.assertIn("municipality", js)
        self.assertIn("addToPipeline", js)
        self.assertIn('data-pipe-add', js)
        self.assertIn("loadMgMunicipalities", js)
        self.assertIn("/api/geo/municipalities", js)
        self.assertIn("renderHomeExecutiveCards", js)
        self.assertIn("Favoritar", js)
        self.assertIn("CAPITAL_KEY", js)
        self.assertIn("AbortController", js)
        self.assertIn("ALERT_RULES_KEY", js)
        css = (
            Path(__file__).resolve().parents[1] / "src/core/static/dashboard.css"
        ).read_text(encoding="utf-8")
        self.assertIn(".app-shell.sidebar-collapsed .nav-label", css)
        self.assertIn("font-size: 0 !important", css)
        self.assertIn(".app-shell.sidebar-collapsed .nav-item", css)
        self.assertNotIn("\n  loadBids();\n})();", js)
        self.assertNotIn("itOnly", js)
        self.assertNotIn("it_only", js)
        self.assertIn('els.dataInicial.value = ""', js)
        self.assertIn('els.dataFinal.value = ""', js)
        self.assertIn("ymdToBr", js)
        self.assertIn("maskBrDate", js)
        # Boot = Dashboard home (não Radar) — sem fetch automático de /api/bids.
        static_js = (Path(__file__).resolve().parents[1] / "src/core/static/dashboard.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("bootstrapServerState()", static_js)
        self.assertIn('setView("home")', static_js)
        self.assertIn("loadRadarFeed()", static_js)
        self.assertIn("opportunityCardHtml", static_js)
        self.assertIn("renderHomeAnalytics", static_js)
        self.assertIn("/api/favorites", static_js)
        self.assertIn("/api/pipeline", static_js)
        self.assertNotIn("Dashboard vazio", static_js)
        self.assertIn('radar: "Radar de Oportunidades', static_js)
        html_path = Path(__file__).resolve().parents[1] / "src/core/static/dashboard.html"
        html = html_path.read_text(encoding="utf-8")
        self.assertIn('placeholder="DD/MM/AAAA"', html)
        self.assertNotIn('id="data_inicial" type="date"', html)

    def test_list_css_uf_select_arrow_spacing(self) -> None:
        status, body, _ = self._request("/static/dashboard.css", raw=True)
        self.assertEqual(status, 200)
        assert isinstance(body, bytes)
        css = body.decode("utf-8")
        self.assertIn("select#uf", css)
        self.assertIn("padding-right: 2.35rem", css)
        self.assertIn("body.debug-logs .source-pill", css)

    def test_detail_page_route(self) -> None:
        status, body, headers = self._request("/bidding/SIM-PNCP-001", raw=True)
        self.assertEqual(status, 200)
        assert isinstance(body, bytes)
        html = body.decode("utf-8")
        self.assertIn("Auditar Edital", html)
        self.assertIn("Resumo do lote", html)
        self.assertNotIn("Despachar para o Slack", html)
        self.assertIn("Favoritar", html)
        self.assertNotIn("Enviar ao Pipeline", html)
        self.assertNotIn("Mais ações", html)
        self.assertIn("detail-action-bar", html)
        self.assertIn("detail-pncp-cta", html)
        self.assertIn("favorite-btn", html)
        self.assertIn("arb-accordion", html)
        self.assertIn("oficiais", html.casefold())
        self.assertIn("menor preço encontrado", html.casefold())
        self.assertNotIn("manual-anchor-input", html)
        self.assertNotIn("KaBuM", html)
        self.assertIn("detail.js", html)
        self.assertIn("detail-secondary", html)
        self.assertIn("arb-coverage", html)
        self.assertIn("Custo Estimado de Aquisição", html)
        self.assertIn("Voltar ao Radar", html)
        self.assertIn("detail-modality", html)
        self.assertIn("detail-open", html)
        self.assertIn("detail-window-note", html)
        self.assertIn("Objeto e informações complementares", html)
        detail_js = (
            Path(__file__).resolve().parents[1] / "src/core/static/detail.js"
        ).read_text(encoding="utf-8")
        self.assertIn("official_description", detail_js)
        self.assertIn("itemDisplayName", detail_js)
        self.assertIn("addNoticeToPipeline", detail_js)
        self.assertIn("runFavoriteToggle", detail_js)
        self.assertIn("apex.dashboard.pipeline", detail_js)
        self.assertIn("Sem cotação", detail_js)
        self.assertIn("arb-empty-quote", detail_js)
        self.assertIn("cleanMarketQuery", detail_js)
        self.assertIn("sumOrganTotals", detail_js)
        self.assertIn("suggested_bid_value", detail_js)
        self.assertIn("target_margin_pct", detail_js)
        self.assertIn("skip_goods_cogs", detail_js)
        self.assertIn("arb-cost-metric", detail_js)
        self.assertIn("Sem Custos de Insumos de Revenda", detail_js)
        dash_js = (
            Path(__file__).resolve().parents[1] / "src/core/static/dashboard.js"
        ).read_text(encoding="utf-8")
        self.assertIn("paintPartialCacheResults", dash_js)
        self.assertIn('params.set("interests"', dash_js)
        self.assertIn("LIVE_FETCH_CLIENT_TIMEOUT_MS", dash_js)
        self.assertIn("stopLiveLoading", dash_js)
        self.assertIn("filter_empty_reason", dash_js)
        self.assertIn(
            "API do PNCP indisponível no momento — exibindo dados salvos no cache",
            dash_js,
        )
        self.assertIn("arb-concession-box", html)
        self.assertIn("arb-cost-metric", html)
        self.assertIn("DETAIL_CACHE_KEY", detail_js)
        self.assertIn("enrichDetailInBackground", detail_js)
        self.assertIn("cache_only", detail_js)
        self.assertNotIn("manual-anchor", detail_js)
        self.assertNotIn("MANUAL_ANCHORS_KEY", detail_js)
        self.assertNotIn("kabum.com.br", detail_js.casefold())
        ctype = dict(headers).get("Content-Type", "")
        self.assertIn("text/html", ctype)

    def test_bid_files_lists_official_attachments(self) -> None:
        class _Files:
            def consultar_arquivos(self, control):
                self.control = control
                return [
                    PncpAttachment(
                        title="Edital",
                        url="https://pncp.gov.br/edital.pdf",
                        document_type="Edital",
                        sequence=1,
                    )
                ]

        status, payload, _ = self._request(
            "/api/bids/02994421000100-1-000063@2026/files",
            _Files(),  # type: ignore[arg-type]
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["items"][0]["title"], "Edital")
        self.assertIn("edital.pdf", payload["items"][0]["url"])

    def test_mg_municipalities_api_and_static(self) -> None:
        status, payload, _ = self._request("/api/geo/municipalities?uf=MG")
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("uf"), "MG")
        self.assertGreaterEqual(int(payload.get("count") or 0), 853)
        names = payload.get("names") or []
        self.assertGreaterEqual(len(names), 853)
        self.assertIn("Muriaé", names)
        self.assertIn("Belo Horizonte", names)
        filtered_status, filtered, _ = self._request(
            "/api/geo/municipalities?uf=MG&q=juiz&limit=5"
        )
        self.assertEqual(filtered_status, 200)
        assert isinstance(filtered, dict)
        self.assertTrue(
            any("Juiz de Fora" == name for name in (filtered.get("names") or []))
        )
        st, body, headers = self._request(
            "/static/data/mg-municipalities.json", raw=True
        )
        self.assertEqual(st, 200)
        assert isinstance(body, bytes)
        self.assertIn("application/json", dict(headers).get("Content-Type", ""))
        self.assertIn(b"Muria", body)

    def test_cache_overview_endpoint(self) -> None:
        status, payload, _ = self._request("/api/cache/overview")
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertIn("total_count", payload)
        self.assertIn("active_count", payload)
        self.assertIn("available_municipalities", payload)
        self.assertIn("highlights", payload)
        self.assertIn("closing_today_count", payload)
        self.assertIn("closing_tomorrow_count", payload)
        self.assertIn("propostas_pendentes_count", payload)

    def test_cache_overview_accepts_interests(self) -> None:
        status, payload, _ = self._request(
            "/api/cache/overview?interests=tecnologia,saude"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(
            list(payload.get("interests") or []),
            ["tecnologia", "saude"],
        )

    def test_favorites_and_pipeline_api_crud(self) -> None:
        status, payload, _ = self._request(
            "/api/favorites",
            method="POST",
            body={
                "control_number": "FUNNEL-1",
                "agency_name": "Pref Teste",
                "uf": "MG",
                "estimated_value": "12000",
            },
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("action"), "add")

        status, listed, _ = self._request("/api/favorites")
        self.assertEqual(status, 200)
        assert isinstance(listed, dict)
        controls = listed.get("controls") or []
        self.assertIn("FUNNEL-1", controls)

        status, pipe, _ = self._request(
            "/api/pipeline",
            method="POST",
            body={
                "control_number": "FUNNEL-1",
                "stage": "oportunidades",
                "agency_name": "Pref Teste",
                "uf": "MG",
            },
        )
        self.assertEqual(status, 200)
        assert isinstance(pipe, dict)
        self.assertTrue(pipe.get("ok"))

        status, moved, _ = self._request(
            "/api/pipeline",
            method="PATCH",
            body={"control_number": "FUNNEL-1", "stage": "analise_edital"},
        )
        self.assertEqual(status, 200)
        assert isinstance(moved, dict)
        self.assertEqual(moved["item"]["stage"], "analise_edital")

        status, board, _ = self._request("/api/pipeline")
        self.assertEqual(status, 200)
        assert isinstance(board, dict)
        self.assertIn("FUNNEL-1", board.get("items") or {})
        self.assertIn("analise_edital", board.get("stages") or [])
        self.assertEqual(len(board.get("stages") or []), 5)

    def test_geo_sp_uses_ibge_chunk(self) -> None:
        status, payload, _ = self._request("/api/geo/municipalities?uf=SP&q=paulo")
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertIn("ibge_chunk", str(payload.get("source") or ""))
        self.assertGreaterEqual(int(payload.get("count") or 0), 640)
        self.assertTrue(
            any("São Paulo" == name for name in (payload.get("names") or []))
        )
        full_status, full, _ = self._request("/api/geo/municipalities?uf=RJ")
        self.assertEqual(full_status, 200)
        assert isinstance(full, dict)
        self.assertGreaterEqual(int(full.get("count") or 0), 90)
        self.assertIn("Rio de Janeiro", full.get("names") or [])

    def test_cache_overview_accepts_uf(self) -> None:
        status, payload, _ = self._request(
            "/api/cache/overview?interests=tecnologia&uf=MG"
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("uf"), "MG")

    def test_cache_overview_accepts_max_value(self) -> None:
        status, payload, _ = self._request(
            "/api/cache/overview?interests=tecnologia&max_value=100000"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("max_value"), "100000.00")
        self.assertIn("relevant_active_count", payload)

    def test_integrations_exposes_slack_connect_urls(self) -> None:
        status, payload, _ = self._request("/api/integrations")
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        slack = payload["slack"]
        self.assertIn("connect_url", slack)
        self.assertIn("api.slack.com/apps", slack["connect_url"])
        self.assertIn("webhook_create_url", slack)
        self.assertEqual(slack["env_var"], "SLACK_WEBHOOK_URL")
        self.assertTrue(payload["alert_rules"]["editable"])

    def test_bids_endpoint_sim_mode_query(self) -> None:
        status, payload, _ = self._request(
            "/api/bids?data_inicial="
            + (date.today() - timedelta(days=2)).strftime("%Y%m%d")
            + "&data_final="
            + (date.today() + timedelta(days=40)).strftime("%Y%m%d")
            + "&mode=sim&status=active"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload["source"], "sim")
        self.assertEqual(payload["mode"], "sim")
        self.assertGreaterEqual(payload["matched"], 1)
        item = payload["items"][0]
        self.assertIn("executive_summary", item)
        self.assertNotIn("object_text", item)
        self.assertIn("metrics", payload)
        self.assertFalse(payload["filters"]["it_only"])

    def test_bids_endpoint_empty_start_default_no_it_only(self) -> None:
        status, payload, _ = self._request(
            "/api/bids?mode=sim&status=active"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload["filters"]["data_inicial"], "")
        self.assertEqual(payload["filters"]["data_final"], "")
        self.assertFalse(payload["filters"]["it_only"])
        start, end = default_date_window()
        self.assertEqual(start, "")
        self.assertEqual(end, "")

    def test_bids_endpoint_sim_search_hd_empty_dates(self) -> None:
        """Fallback sim + search=hd com datas vazias deve devolver itens (não matched=0)."""
        status, payload, _ = self._request(
            "/api/bids?search=hd&mode=sim&status=active"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload["source"], "sim")
        self.assertEqual(payload["filters"]["data_inicial"], "")
        self.assertEqual(payload["filters"]["data_final"], "")
        self.assertGreater(payload["matched"], 0)
        self.assertGreaterEqual(len(payload["items"]), 1)
        controls = {row["control_number"] for row in payload["items"]}
        self.assertIn("SIM-PNCP-005", controls)

    def test_sim_mode_search_ssd_and_notebook(self) -> None:
        result_ssd = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="ssd",
                status="active",
                it_only=False,
            ),
            today=datetime(2026, 10, 22).date(),
            mode="sim",
        )
        self.assertGreater(result_ssd.matched, 0)
        self.assertIn(
            "SIM-PNCP-006", {row.control_number for row in result_ssd.items}
        )
        result_nb = load_dashboard(
            DashboardFilters(
                data_inicial="",
                data_final="",
                search="notebook",
                status="active",
                it_only=False,
            ),
            today=datetime(2026, 10, 22).date(),
            mode="sim",
        )
        self.assertGreater(result_nb.matched, 0)
        self.assertIn(
            "SIM-PNCP-001", {row.control_number for row in result_nb.items}
        )

    def test_integrations_endpoint_masks_webhook(self) -> None:
        previous = os.environ.get("SLACK_WEBHOOK_URL")
        try:
            os.environ["SLACK_WEBHOOK_URL"] = (
                "https://hooks.slack.com/services/T00/B00/SECRETTOKEN123"
            )
            from config.settings import get_settings

            get_settings.cache_clear()
            status, payload, _ = self._request("/api/integrations")
            self.assertEqual(status, 200)
            assert isinstance(payload, dict)
            slack = payload["slack"]
            self.assertTrue(slack["configured"])
            self.assertIn("…", slack["webhook_masked"])
            self.assertNotIn("SECRETTOKEN123", slack["webhook_masked"])
            self.assertEqual(payload["alert_rules"]["margin_threshold_pct"], 20)
        finally:
            if previous is None:
                os.environ.pop("SLACK_WEBHOOK_URL", None)
            else:
                os.environ["SLACK_WEBHOOK_URL"] = previous
            from config.settings import get_settings

            get_settings.cache_clear()

    def test_bids_endpoint_uf_filter(self) -> None:
        # Datas vazias: janela relativa dos fixtures sim não deve ser pinada a YMD fixos.
        status, payload, _ = self._request(
            "/api/bids?mode=sim&status=all&uf=SP&it_only=1"
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload["items"])
        self.assertTrue(all(row["uf"] == "SP" for row in payload["items"]))

    def test_bids_endpoint_value_filter_and_sort(self) -> None:
        notices = [
            _notice("V1", "Aquisição de notebooks", value="1000.00", close_at=(date.today() + timedelta(days=10)).isoformat() + "T12:00:00"),
            _notice("V2", "Aquisição de notebooks", value="8000.00", close_at=(date.today() + timedelta(days=8)).isoformat() + "T12:00:00"),
            _notice("V3", "Aquisição de notebooks", value="3000.00", close_at=(date.today() + timedelta(days=12)).isoformat() + "T12:00:00"),
        ]
        pncp = _Pncp(BiddingScan(items=notices, pages_read=1))
        query = urlencode(
            {
                "data_inicial": (date.today() - timedelta(days=1)).strftime("%Y%m%d"),
                "data_final": (date.today() + timedelta(days=30)).strftime("%Y%m%d"),
                "status": "active",
                "it_only": "1",
                "min_value": "2000",
                "max_value": "9000",
                "sort": "value_desc",
            }
        )
        status, payload, _ = self._request(f"/api/bids?{query}", pncp=pncp)
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        controls = [row["control_number"] for row in payload["items"]]
        self.assertEqual(controls, ["V2", "V3"])
        self.assertEqual(payload["filters"]["sort"], "value_desc")
        self.assertEqual(payload["filters"]["min_value"], "2000")

    def test_bids_endpoint_uses_portal_term_search(self) -> None:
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
                "data_inicial": (date.today() - timedelta(days=5)).strftime("%Y%m%d"),
                "data_final": (date.today() + timedelta(days=40)).strftime("%Y%m%d"),
                "status": "active",
                "search": "notebook",
                "it_only": "1",
                "live": "1",
            }
        )
        status, payload, _ = self._request(f"/api/bids?{query}", pncp=pncp)
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload["matched"], 1)
        self.assertEqual(payload["items"][0]["control_number"], "PNCP-9")
        self.assertEqual(pncp.buscar_calls[0][0], "notebook")
        self.assertEqual(pncp.calls, [])
        self.assertTrue(pncp.search_calls[0][-1])  # parallel=True

    def test_bids_endpoint_rejects_bad_status(self) -> None:
        status, payload, _ = self._request(
            "/api/bids?data_inicial=20261001&data_final=20261022&status=weird"
        )
        self.assertEqual(status, 400)
        assert isinstance(payload, dict)
        self.assertIn("status", payload["error"])

    def test_bids_endpoint_live_pncp_failure_soft_sqlite_not_sim(self) -> None:
        """Falha live → 200 soft (sqlite/vazio) — nunca SIM / nunca 503 para listagem."""
        broken = _BrokenPncp(PncpRateLimitError("PNCP limitou a taxa", retry_after=1.0))
        status, payload, _ = self._request(
            "/api/bids?data_inicial=20261001&data_final=20261022&status=active",
            pncp=broken,  # type: ignore[arg-type]
            mode="live",
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertNotEqual(payload.get("source"), "sim")
        self.assertTrue(payload.get("fallback_reason"))
        self.assertFalse(any(
            str(item.get("control_number", "")).startswith("SIM-")
            for item in (payload.get("items") or [])
        ))

    def test_bids_endpoint_live_connection_failure_soft_sqlite(self) -> None:
        broken = _BrokenPncp(PncpConnectionError("Falha de conexão com o PNCP."))
        status, payload, _ = self._request(
            "/api/bids?uf=MG&status=active",
            pncp=broken,  # type: ignore[arg-type]
            mode="live",
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload.get("source"), "sqlite")
        self.assertTrue(payload.get("fallback_reason"))
        self.assertIn("cache local", payload["fallback_reason"].casefold())

    def test_bid_detail_api(self) -> None:
        status, payload, _ = self._request(
            f"/api/bids/{quote('SIM-PNCP-002')}",
            mode="sim",
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertEqual(payload["control_number"], "SIM-PNCP-002")
        self.assertIn("nobreak", payload["object_text"].casefold())
        self.assertTrue(payload["executive_summary"])
        self.assertIn("arbitration", payload)
        arb = payload["arbitration"]
        self.assertIn("estimated_gross_margin_pct", arb)
        self.assertIn("estimated_acquisition_cost", arb)
        self.assertIn("viability_label", arb)
        self.assertIn(arb["viability"], ("alta", "media", "risco", "cotacao"))

    def test_bid_detail_api_not_found(self) -> None:
        status, payload, _ = self._request("/api/bids/MISSING-ID", mode="sim")
        self.assertEqual(status, 404)
        assert isinstance(payload, dict)
        self.assertIn("não encontrado", payload["error"].casefold())

    def test_audit_endpoint_returns_structured_margin(self) -> None:
        status, payload, _ = self._request(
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
        assert isinstance(payload, dict)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload.get("unified"))
        self.assertEqual(payload["requisitos_tecnicos"], "Intel i5")
        self.assertEqual(payload["completion_id"], "cmp-audit")
        # Margem unificada: local arbitrage_engine prevalece quando disponível.
        self.assertIsNotNone(payload.get("estimated_margin_pct"))
        self.assertIn("arbitration", payload)
        self.assertIn(
            payload["arbitration"]["viability_label"],
            (
                "Margem Alta",
                "Média",
                "Risco",
                "Estimativa de catálogo — informe o custo do fornecedor",
            ),
        )
        # Grok market estimate still exposed on the audit payload.
        self.assertEqual(Decimal(str(payload.get("market_estimate"))), Decimal("70000"))

    def test_audit_endpoint_degrades_without_api_key(self) -> None:
        def boom():
            raise SettingsError("XAI_API_KEY não está definida no ambiente.")

        status, payload, _ = self._request(
            "/api/audit",
            method="POST",
            body={
                "control_number": "PNCP-9-NOKEY",
                "object_text": "notebook",
                "force_refresh": True,
            },
            grok_factory=boom,
        )
        self.assertEqual(status, 503)
        assert isinstance(payload, dict)
        self.assertFalse(payload["ok"])
        self.assertIn("XAI_API_KEY", payload["error"])

    def test_audit_cache_only_miss_does_not_call_grok(self) -> None:
        called = {"n": 0}

        def boom():
            called["n"] += 1
            raise SettingsError("XAI_API_KEY não está definida no ambiente.")

        status, payload, _ = self._request(
            "/api/audit",
            method="POST",
            body={
                "control_number": "PNCP-CACHE-MISS-ONLY",
                "object_text": "notebook",
                "cache_only": True,
            },
            grok_factory=boom,
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload.get("cache_miss"))
        self.assertEqual(called["n"], 0)

    def test_dispatch_endpoint_mocked_webhook(self) -> None:
        calls: list[dict] = []

        def dispatcher(notice, *, panel=None, public_base_url=None, **_kwargs):
            calls.append(
                {
                    "control": notice.control_number,
                    "margin": panel.estimated_gross_margin_pct if panel else None,
                    "base": public_base_url,
                }
            )
            return SlackDispatchResult(
                ok=True,
                notified=True,
                control_number=notice.control_number,
            )

        status, payload, _ = self._request(
            "/api/dispatch",
            method="POST",
            body={
                "control_number": "PNCP-DISP",
                "object_text": "Aquisição de 10 notebooks",
                "estimated_value": "60000",
                "agency_name": "Órgão",
                "uf": "DF",
                "proposal_close_at": "2026-11-01T18:00:00-03:00",
                "public_base_url": "https://apex.example",
            },
            slack_dispatcher=dispatcher,
        )
        self.assertEqual(status, 200)
        assert isinstance(payload, dict)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["notified"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["control"], "PNCP-DISP")
        self.assertEqual(calls[0]["margin"], Decimal("25.00"))

    def test_dispatch_endpoint_missing_webhook(self) -> None:
        def dispatcher(notice, **_kwargs):
            return SlackDispatchResult(
                ok=False,
                notified=False,
                error="SLACK_WEBHOOK_URL não está definida no ambiente.",
                control_number=notice.control_number,
            )

        status, payload, _ = self._request(
            "/api/dispatch",
            method="POST",
            body={"control_number": "PNCP-X", "object_text": "notebook", "estimated_value": "1000"},
            slack_dispatcher=dispatcher,
        )
        self.assertEqual(status, 503)
        assert isinstance(payload, dict)
        self.assertFalse(payload["ok"])
        self.assertIn("SLACK_WEBHOOK_URL", payload["error"])


if __name__ == "__main__":
    unittest.main()
