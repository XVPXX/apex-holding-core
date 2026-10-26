"""Listagem e filtros de licitações para o dashboard web."""

from __future__ import annotations

import logging
import os
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.db_cache import BiddingDbCache, countdown_fields
from src.modules.bidding.filters import (
    filter_it_opportunities,
    fold_text,
    is_active,
    overlaps_window,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BRAZIL_UFS,
    DEFAULT_SEARCH_STATUS,
    LIVE_PROPOSTA_MAX_PAGES,
    MIN_PAGE_SIZE,
    PROPOSTA_MAX_PAGES,
    BiddingNotice,
    BiddingScan,
    PncpClient,
    PncpConnectionError,
    PncpError,
    PncpLotItem,
    PncpRateLimitError,
    edital_public_url_for_control,
    filter_active_notices,
    parse_control_number,
    sanitize_search_term,
    simulated_notices,
    window_bounds,
)
from src.modules.bidding.geo_matcher import logistics_fields_for_notice
from src.modules.bidding.market_matcher import (
    ArbitrationPanel,
    build_arbitration_panel,
    panel_to_dict,
)
from src.modules.bidding.summary import summarize_object
from src.modules.grok_client import GrokClient

LOGGER = logging.getLogger("src.modules.bidding.dashboard")

StatusFilter = Literal["all", "active", "closed"]
SortMode = Literal["close_asc", "close_desc", "value_desc", "value_asc"]
OfferKind = Literal["all", "produto", "servico"]
# Slugs alinhados a `codigoModalidadeContratacao` da API pública PNCP.
ModalityFilter = Literal[
    "all",
    "pregao_eletronico",
    "dispensa",
    "credenciamento",
    "concorrencia_eletronica",
]
DataSource = Literal["live", "cache", "sim", "sqlite"]
DashboardMode = Literal["live", "cache", "sim", "auto"]

# Códigos oficiais PNCP (`codigoModalidadeContratacao`).
PNCP_MODALITY_CODES: dict[str, int | None] = {
    "all": None,
    "pregao_eletronico": 6,
    "dispensa": 8,
    "credenciamento": 12,
    "concorrencia_eletronica": 4,
}
PNCP_MODALITY_NAME_HINTS: dict[str, tuple[str, ...]] = {
    "pregao_eletronico": ("pregao - eletronico", "pregao eletronico"),
    "dispensa": ("dispensa",),
    "credenciamento": ("credenciamento",),
    "concorrencia_eletronica": (
        "concorrencia - eletronica",
        "concorrencia eletronica",
    ),
}
# Cache fino de produtos → live com Pregão Eletrônico (aquisição).
_PRODUTO_LIVE_MODALITY_CODE = 6
_PRODUTO_CACHE_THIN_FLOOR = 10

# Tokens curtos dos atalhos do Radar — evita timeout PNCP em queries longas.
# Mantidos em sync com `data-q` em `src/core/static/dashboard.html`.
CATEGORY_CHIP_QUERIES: dict[str, str] = {
    "Tecnologia & TI": "tecnologia",
    "Obras & Engenharia": "obra",
    "Veículos & Autopeças": "veiculo",
    "Saúde & Insumos": "saude",
    "Serviços Gerais": "servicos",
}

# Quando o usuário só marca interesse (sem termo livre), o live PNCP usa este `q=`
# em vez de browse UF-only (mais lento e sem foco no chip).
INTEREST_LIVE_QUERIES: dict[str, str] = {
    "tecnologia": "informatica",
    "obra": "pavimentacao",
    "veiculo": "veiculo",
    "saude": "medicamento",
    "servicos": "limpeza",
}

_SQLITE_BEST_EFFORT_LIMIT = 500

_NOTICE_LOCK = threading.Lock()
_NOTICE_BY_CONTROL: dict[str, BiddingNotice] = {}


class DashboardFilters(BaseModel):
    """Critérios de consulta do dashboard."""

    model_config = ConfigDict(frozen=True)

    data_inicial: str
    data_final: str
    search: str = ""
    status: StatusFilter = "active"
    uf: str = ""
    municipality: str = ""
    it_only: bool = False
    tamanho_pagina: int = 10
    min_value: Decimal | None = None
    max_value: Decimal | None = None
    sort: SortMode = "close_asc"
    offer_kind: OfferKind = "all"
    modality: ModalityFilter = "all"
    # Chips de interesse (TI/Obras/Saúde/…) — filtro estrito no objeto.
    interests: tuple[str, ...] = Field(default_factory=tuple)


class DashboardRow(BaseModel):
    """Linha normalizada para a tabela do dashboard (resumo, sem objeto longo)."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    executive_summary: str
    summary_source: str = "heuristic"
    agency_name: str
    uf: str
    municipality: str = ""
    modality_name: str
    status_name: str
    status: StatusFilter
    estimated_value: str | None = None
    budget_secret: bool = False
    proposal_open_at: str | None = None
    proposal_close_at: str | None = None
    seconds_remaining: int | None = None
    countdown_label: str = ""
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)
    detail_path: str = ""
    distance_km: float | None = None
    low_logistics_cost: bool = False
    logistics_badge: str = ""


class DashboardMetrics(BaseModel):
    """Indicadores rápidos da listagem filtrada."""

    model_config = ConfigDict(frozen=True)

    matched: int = 0
    active: int = 0
    closed: int = 0
    uf_count: int = 0
    total_estimated_value: str | None = None


class DashboardResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[DashboardRow]
    scanned: int
    matched: int
    truncated: bool = False
    pages_read: int = 0
    filters: DashboardFilters
    source: DataSource = "live"
    mode: DashboardMode = "auto"
    fallback_reason: str | None = None
    metrics: DashboardMetrics = Field(default_factory=DashboardMetrics)
    available_ufs: tuple[str, ...] = Field(default_factory=tuple)
    available_municipalities: tuple[str, ...] = Field(default_factory=tuple)
    # Hybrid search: true when empty SQLite miss triggered an immediate PNCP call.
    live_fetch: bool = False
    # Contagens honestas do pool pré-filtro de kind/modalidade (transparência UX).
    kind_counts: dict[str, int] = Field(default_factory=dict)
    modality_counts: dict[str, int] = Field(default_factory=dict)
    live_modality_code: int | None = None
    # True when live results were upserted into SQLite during this request.
    hydrated_from_live: bool = False
    # Contagens de diagnóstico (API bruta × pós-filtro de tags).
    api_item_count: int | None = None
    interest_matched_count: int | None = None
    # Aviso quando tags/interesses zeram um pool regional não-vazio.
    filter_empty_reason: str | None = None


class NoticeDetail(BaseModel):
    """Payload completo para a página de detalhe."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    executive_summary: str
    summary_source: str = "heuristic"
    object_text: str = ""
    complementary_info: str = ""
    agency_name: str = ""
    uf: str = ""
    municipality: str = ""
    modality_name: str = ""
    status_name: str = ""
    status: StatusFilter = "all"
    estimated_value: str | None = None
    budget_secret: bool = False
    proposal_open_at: str | None = None
    proposal_close_at: str | None = None
    seconds_remaining: int | None = None
    countdown_label: str = ""
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)
    detail_path: str = ""
    source: DataSource = "live"
    arbitration: dict = Field(default_factory=dict)
    distance_km: float | None = None
    low_logistics_cost: bool = False
    logistics_badge: str = ""


def notice_status(notice: BiddingNotice, *, today: date | None = None) -> StatusFilter:
    """Classifica a contratação como active ou closed."""
    return "active" if is_active(notice, today=today) else "closed"


def matches_search(notice: BiddingNotice, search: str) -> bool:
    """Busca textual em controle, objeto, órgão e UF."""
    query = fold_text((search or "").strip())
    if not query:
        return True
    haystack = fold_text(
        " ".join(
            [
                notice.control_number,
                notice.object_text,
                notice.complementary_info,
                notice.agency_name,
                notice.uf,
                notice.modality_name,
                notice.status_name,
            ]
        )
    )
    return query in haystack


def matches_status(
    notice: BiddingNotice,
    status: StatusFilter,
    *,
    today: date | None = None,
) -> bool:
    if status == "all":
        return True
    return notice_status(notice, today=today) == status


def matches_municipality(notice: BiddingNotice, municipality: str) -> bool:
    """Filtro por município (casefold / fold accents). Vazio = sem filtro."""
    wanted = fold_text((municipality or "").strip())
    if not wanted:
        return True
    return fold_text(notice.municipality or "") == wanted


def matches_uf(notice: BiddingNotice, uf: str) -> bool:
    """Filtro por UF (Estado). Vazio / BR / ALL = nacional. Aceita lista CSV."""
    wanted_raw = (uf or "").strip()
    if not wanted_raw:
        return True
    parts = [
        part.strip().casefold()
        for part in wanted_raw.replace(";", ",").split(",")
        if part.strip()
    ]
    if not parts:
        return True
    if any(part in ("all", "*", "br", "brasil", "national") for part in parts):
        return True
    notice_uf = (notice.uf or "").strip().casefold()
    return notice_uf in parts


def matches_value_range(
    notice: BiddingNotice,
    *,
    min_value: Decimal | None = None,
    max_value: Decimal | None = None,
) -> bool:
    """Filtro por faixa de valor estimado (R$). Sem valor no edital = fora da faixa."""
    if min_value is None and max_value is None:
        return True
    value = notice.estimated_value
    if value is None:
        return False
    if min_value is not None and value < min_value:
        return False
    if max_value is not None and value > max_value:
        return False
    return True


_SERVICE_HINTS = (
    "servico",
    "serviço",
    "servicos",
    "serviços",
    "prestacao",
    "prestação",
    "credenciamento",
    "mao de obra",
    "mão de obra",
    "consultoria",
    "locacao de serv",
    "locação de serv",
    "manutencao",
    "manutenção",
    "vigilancia",
    "vigilância",
    "limpeza",
    "terceiriz",
)
_PRODUCT_HINTS = (
    "aquisicao",
    "aquisição",
    "fornecimento",
    "compra de",
    "material",
    "equipamento",
    "produto",
    "mercadoria",
    "insumo",
    "pecas",
    "peças",
)


def classify_offer_kind(notice: BiddingNotice) -> Literal["produto", "servico"]:
    """Heurística produto × serviço a partir do objeto (+ modalidade como sinal fraco).

    O PNCP não expõe Material/Serviço na listagem — só nos itens do edital
    (`materialOuServico`). Aqui usamos dicas no objeto: aquisição/fornecimento
    → produto; prestação/mão de obra → serviço.

    Credenciamento **não** força serviço: muitos credenciamentos oficiais são
    de fornecimento (Material). Empate com dicas de produto → produto.
    Modalidades tipicamente de compra (pregão/dispensa) sem dica → produto.
    """
    from src.modules.bidding.filters import fold_text

    modality = fold_text(notice.modality_name or "")
    blob = fold_text(
        " ".join(
            [
                notice.modality_name or "",
                notice.object_text or "",
                notice.complementary_info or "",
            ]
        )
    )
    service_hits = sum(1 for hint in _SERVICE_HINTS if hint in blob)
    product_hits = sum(1 for hint in _PRODUCT_HINTS if hint in blob)
    if product_hits > service_hits:
        return "produto"
    if service_hits > product_hits:
        return "servico"
    if product_hits and service_hits:
        # Empate (ex.: "credenciamento" + "fornecimento") → produto.
        return "produto"
    if product_hits:
        return "produto"
    if service_hits:
        return "servico"
    if "pregao" in modality or "dispensa" in modality:
        return "produto"
    return "servico"


def matches_offer_kind(
    notice: BiddingNotice,
    offer_kind: OfferKind | str | None,
) -> bool:
    """Filtro produto / serviço / todos."""
    kind = (offer_kind or "all").strip().casefold()
    if kind in ("", "all", "*", "ambos", "tudo"):
        return True
    if kind not in ("produto", "servico"):
        return True
    return classify_offer_kind(notice) == kind


def normalize_modality_filter(value: str | None) -> ModalityFilter:
    """Normaliza slug de modalidade (UI / query) → ModalityFilter."""
    raw = (value or "all").strip().casefold().replace(" ", "_").replace("-", "_")
    aliases = {
        "": "all",
        "all": "all",
        "*": "all",
        "todas": "all",
        "tudo": "all",
        "pregao": "pregao_eletronico",
        "pregao_eletronico": "pregao_eletronico",
        "pregao_eletrnico": "pregao_eletronico",
        "pregão_eletrônico": "pregao_eletronico",
        "6": "pregao_eletronico",
        "dispensa": "dispensa",
        "8": "dispensa",
        "credenciamento": "credenciamento",
        "12": "credenciamento",
        "concorrencia": "concorrencia_eletronica",
        "concorrencia_eletronica": "concorrencia_eletronica",
        "concorrência_eletrônica": "concorrencia_eletronica",
        "4": "concorrencia_eletronica",
    }
    cleaned = aliases.get(raw, raw)
    if cleaned not in PNCP_MODALITY_CODES:
        return "all"
    return cleaned  # type: ignore[return-value]


def modality_code_for(modality: ModalityFilter | str | None) -> int | None:
    """Código PNCP `codigoModalidadeContratacao` ou None (= todas)."""
    slug = normalize_modality_filter(None if modality is None else str(modality))
    return PNCP_MODALITY_CODES.get(slug)


def resolve_live_modality_code(filters: DashboardFilters) -> int | None:
    """Código enviado ao PNCP no live: modalidade explícita ou bias de produto.

    - Modalidade escolhida na UI → código oficial.
    - `offer_kind=produto` sem modalidade → Pregão Eletrônico (6), onde a
      maior parte das aquisições de Material aparece no portal.
    """
    explicit = modality_code_for(filters.modality)
    if explicit is not None:
        return explicit
    if filters.offer_kind == "produto":
        return _PRODUTO_LIVE_MODALITY_CODE
    return None


def matches_modality(
    notice: BiddingNotice,
    modality: ModalityFilter | str | None,
) -> bool:
    """Filtro local por nome de modalidade (após live ou no cache SQLite)."""
    from src.modules.bidding.filters import fold_text

    slug = normalize_modality_filter(None if modality is None else str(modality))
    if slug == "all":
        return True
    hints = PNCP_MODALITY_NAME_HINTS.get(slug) or ()
    folded = fold_text(notice.modality_name or "")
    if not folded:
        return False
    return any(hint in folded for hint in hints)


def count_offer_kinds(notices: list[BiddingNotice]) -> dict[str, int]:
    """Contagem produto/serviço no pool (transparência do feed)."""
    counts = {"produto": 0, "servico": 0}
    for notice in notices:
        counts[classify_offer_kind(notice)] += 1
    return counts


def count_modalities(notices: list[BiddingNotice]) -> dict[str, int]:
    """Contagem por nome de modalidade no pool."""
    counts: dict[str, int] = {}
    for notice in notices:
        label = (notice.modality_name or "").strip() or "(sem modalidade)"
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def sort_notices(
    notices: list[BiddingNotice],
    sort: SortMode,
) -> list[BiddingNotice]:
    """Ordena por encerramento ou valor estimado (asc/desc)."""
    items = list(notices)
    if sort in ("value_desc", "value_asc"):
        ascending = sort == "value_asc"

        def value_key(notice: BiddingNotice) -> tuple:
            value = notice.estimated_value
            if value is None:
                return (1, Decimal("0"))
            return (0, value if ascending else -value)

        items.sort(key=value_key)
        return items

    # close_asc — urgentes; close_desc — prazo mais longo primeiro
    reverse_close = sort == "close_desc"

    def close_key(notice: BiddingNotice) -> tuple:
        close_at = notice.proposal_close_at
        if close_at is None:
            return (1, datetime.max.replace(tzinfo=BRASILIA))
        # Invert via timestamp sign for desc without reversing unstable ties oddly.
        if reverse_close:
            return (0, -close_at.timestamp())
        return (0, close_at.timestamp())

    items.sort(key=close_key)
    return items


def detail_path_for(control_number: str) -> str:
    from urllib.parse import quote

    return f"/bidding/{quote(control_number or '', safe='')}"


def remember_notices(notices: list[BiddingNotice]) -> None:
    """Indexa avisos em memória para a página de detalhe."""
    with _NOTICE_LOCK:
        for notice in notices:
            if notice.control_number:
                _NOTICE_BY_CONTROL[notice.control_number] = notice


def clear_notice_index() -> None:
    with _NOTICE_LOCK:
        _NOTICE_BY_CONTROL.clear()


def get_indexed_notice(control_number: str) -> BiddingNotice | None:
    key = unquote((control_number or "").strip())
    with _NOTICE_LOCK:
        return _NOTICE_BY_CONTROL.get(key)


def _serialize_estimated_value(notice: BiddingNotice) -> tuple[str | None, bool]:
    """Valor monetário serializado + flag de orçamento sigiloso (Lei 14.133)."""
    secret = bool(getattr(notice, "budget_secret", False))
    amount = notice.estimated_value
    if secret or (amount is not None and amount == 0):
        return None, True
    if amount is None:
        return None, False
    return f"{amount:.2f}", False


def serialize_notice(
    notice: BiddingNotice,
    *,
    today: date | None = None,
    grok_client: GrokClient | None = None,
    include_object: bool = False,
) -> DashboardRow:
    status = notice_status(notice, today=today)
    value, budget_secret = _serialize_estimated_value(notice)
    summary = summarize_object(notice.object_text, grok_client=grok_client)
    # Listagem não inclui object_text longo — só o resumo executivo.
    _ = include_object  # reservado / API estável
    logistics = logistics_fields_for_notice(
        municipality=notice.municipality,
        agency_name=notice.agency_name,
        uf=notice.uf,
    )
    countdown = countdown_fields(notice.proposal_close_at)
    return DashboardRow(
        control_number=notice.control_number,
        executive_summary=summary.text,
        summary_source=summary.source,
        agency_name=notice.agency_name,
        uf=notice.uf,
        municipality=str(logistics["municipality"] or notice.municipality or ""),
        modality_name=notice.modality_name,
        status_name=notice.status_name or status,
        status=status,
        estimated_value=value,
        budget_secret=budget_secret,
        proposal_open_at=_fmt_dt(notice.proposal_open_at),
        proposal_close_at=_fmt_dt(notice.proposal_close_at),
        seconds_remaining=countdown["seconds_remaining"],  # type: ignore[arg-type]
        countdown_label=str(countdown["countdown_label"] or ""),
        source_url=notice.source_url,
        matched_terms=notice.matched_terms,
        detail_path=detail_path_for(notice.control_number),
        distance_km=logistics["distance_km"],  # type: ignore[arg-type]
        low_logistics_cost=bool(logistics["low_logistics_cost"]),
        logistics_badge=str(logistics["logistics_badge"] or ""),
    )


def serialize_notice_detail(
    notice: BiddingNotice,
    *,
    today: date | None = None,
    source: DataSource = "live",
    grok_client: GrokClient | None = None,
    arbitration: ArbitrationPanel | None = None,
    official_items: list[PncpLotItem] | tuple[PncpLotItem, ...] | None = None,
    pncp_client: PncpClient | None = None,
    fetch_official_items: bool = True,
) -> NoticeDetail:
    status = notice_status(notice, today=today)
    value, budget_secret = _serialize_estimated_value(notice)
    # Resumo local rápido — Grok só sob demanda (auditoria), não no paint inicial.
    summary = summarize_object(notice.object_text, grok_client=None)
    items = official_items
    if items is None and arbitration is None and fetch_official_items:
        items = _load_official_items(notice.control_number, pncp_client=pncp_client)
    # Itens oficiais com orcamentoSigiloso reforçam o flag do edital.
    if items and any(getattr(item, "budget_secret", False) for item in items):
        budget_secret = True
        value = None
        if not getattr(notice, "budget_secret", False) or notice.estimated_value is not None:
            notice = notice.model_copy(
                update={"budget_secret": True, "estimated_value": None}
            )
    panel = arbitration or build_arbitration_panel(
        notice,
        official_items=items,
    )
    logistics = logistics_fields_for_notice(
        municipality=notice.municipality,
        agency_name=notice.agency_name,
        uf=notice.uf,
    )
    countdown = countdown_fields(notice.proposal_close_at)
    source_url = (notice.source_url or "").strip()
    # Sempre preferir /app/editais/{cnpj}/{ano}/{sequencial} quando o controle parseia.
    edital_url = edital_public_url_for_control(notice.control_number)
    if edital_url:
        source_url = edital_url
    arb = panel_to_dict(panel)
    if budget_secret:
        arb["budget_secret"] = True
        arb["max_bid_value"] = None
    return NoticeDetail(
        control_number=notice.control_number,
        executive_summary=summary.text,
        summary_source=summary.source,
        object_text=notice.object_text,
        complementary_info=notice.complementary_info,
        agency_name=notice.agency_name,
        uf=notice.uf,
        municipality=str(logistics["municipality"] or notice.municipality or ""),
        modality_name=notice.modality_name,
        status_name=notice.status_name or status,
        status=status,
        estimated_value=value,
        budget_secret=budget_secret,
        proposal_open_at=_fmt_dt(notice.proposal_open_at),
        proposal_close_at=_fmt_dt(notice.proposal_close_at),
        seconds_remaining=countdown["seconds_remaining"],  # type: ignore[arg-type]
        countdown_label=str(countdown["countdown_label"] or ""),
        source_url=source_url,
        matched_terms=notice.matched_terms,
        detail_path=detail_path_for(notice.control_number),
        source=source,
        arbitration=arb,
        distance_km=logistics["distance_km"],  # type: ignore[arg-type]
        low_logistics_cost=bool(logistics["low_logistics_cost"]),
        logistics_badge=str(logistics["logistics_badge"] or ""),
    )


def _load_official_items(
    control_number: str,
    *,
    pncp_client: PncpClient | None = None,
) -> list[PncpLotItem] | None:
    """Busca itens oficiais PNCP; falha graciosa (None) se controle inválido/rede."""
    if parse_control_number(control_number) is None:
        return None
    client = pncp_client or PncpClient(use_cache=True)
    try:
        items = client.consultar_itens(control_number)
    except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
        LOGGER.info(
            "dashboard.official_items_unavailable control=%s error=%s",
            control_number,
            exc,
        )
        return None
    except Exception as exc:  # pragma: no cover — rede/JSON inesperado
        LOGGER.warning(
            "dashboard.official_items_failed control=%s error=%s",
            control_number,
            exc,
        )
        return None
    return items or None


def apply_dashboard_filters(
    notices: list[BiddingNotice],
    filters: DashboardFilters,
    *,
    today: date | None = None,
    local_search: bool = True,
) -> list[BiddingNotice]:
    """Aplica filtros de listagem (multisector por padrão).

    `it_only` é opcional (análise); a lista/busca do dashboard não força TI.
    Quando a listagem veio da busca nativa `?q=`, use `local_search=False`
    para não re-filtrar o termo no cliente.

    Datas e faixa de valor são **filtros secundários em memória** — aplicados
    depois do retorno da API, nunca como params HTTP na busca por termo.
    Janela de datas só entra se o usuário preencheu Data Inicial e/ou Data Final;
    campos vazios (default da UI) **não** descartam resultados da API.
    """
    date_window = optional_date_window(filters.data_inicial, filters.data_final)
    if filters.it_only:
        if date_window is None:
            pool = _filter_it_without_date_window(notices, today=today)
            apply_date = False
            start = end = None
        else:
            start, end = date_window
            pool = filter_it_opportunities(
                notices, start=start, end=end, today=today
            )
            # filter_it_opportunities já aplica overlaps_window
            apply_date = False
    else:
        pool = list(notices)
        if date_window is None:
            apply_date = False
            start = end = None
        else:
            start, end = date_window
            apply_date = True
    selected: list[BiddingNotice] = []
    for notice in pool:
        if (
            apply_date
            and start is not None
            and end is not None
            and not overlaps_window(notice, start=start, end=end)
        ):
            continue
        if not matches_status(notice, filters.status, today=today):
            continue
        if not matches_uf(notice, filters.uf):
            continue
        if not matches_municipality(notice, filters.municipality):
            continue
        if local_search and not matches_search(notice, filters.search):
            continue
        if not matches_value_range(
            notice,
            min_value=filters.min_value,
            max_value=filters.max_value,
        ):
            continue
        if not matches_offer_kind(notice, filters.offer_kind):
            continue
        if not matches_modality(notice, filters.modality):
            continue
        if getattr(filters, "interests", None) and not _matches_interests(
            notice, filters.interests
        ):
            continue
        selected.append(notice)
    return selected


def _matches_interests(
    notice: BiddingNotice, interests: tuple[str, ...] | list[str] | None
) -> bool:
    """Delega ao motor estrito de tags (descarta concessão/imóvel sob TI etc.)."""
    if not interests:
        return True
    from src.modules.bidding.db_cache import notice_matches_interests

    return notice_matches_interests(notice, interests)


def _filter_it_without_date_window(
    notices: list[BiddingNotice],
    *,
    today: date | None = None,
) -> list[BiddingNotice]:
    """Escopo TI + ativas, sem filtro de janela de datas (datas vazias na UI)."""
    from src.modules.bidding.filters import is_active, matched_it_terms

    selected: list[BiddingNotice] = []
    for notice in notices:
        if not is_active(notice, today=today):
            continue
        terms = matched_it_terms(notice.object_text, notice.complementary_info)
        if not terms:
            continue
        selected.append(notice.model_copy(update={"matched_terms": terms}))
    return selected


def build_metrics(
    notices: list[BiddingNotice],
    *,
    today: date | None = None,
) -> DashboardMetrics:
    active = 0
    closed = 0
    total = Decimal("0")
    has_value = False
    ufs: set[str] = set()
    for notice in notices:
        if notice_status(notice, today=today) == "active":
            active += 1
        else:
            closed += 1
        if notice.uf:
            ufs.add(notice.uf.strip().upper())
        if getattr(notice, "budget_secret", False):
            continue
        if notice.estimated_value is not None and notice.estimated_value != 0:
            total += notice.estimated_value
            has_value = True
    return DashboardMetrics(
        matched=len(notices),
        active=active,
        closed=closed,
        uf_count=len(ufs),
        total_estimated_value=f"{total:.2f}" if has_value else None,
    )


def available_ufs(notices: list[BiddingNotice]) -> tuple[str, ...]:
    """UFs presentes no resultado; fallback canônico = 27 UFs brasileiras."""
    values = sorted(
        {
            (notice.uf or "").strip().upper()
            for notice in notices
            if (notice.uf or "").strip()
        }
    )
    return tuple(values) if values else BRAZIL_UFS


def available_municipalities(notices: list[BiddingNotice]) -> tuple[str, ...]:
    """Municípios distintos presentes no pool (ordenados), para o filtro do Radar."""
    values = sorted(
        {
            (notice.municipality or "").strip()
            for notice in notices
            if (notice.municipality or "").strip()
        },
        key=lambda name: fold_text(name),
    )
    return tuple(values)


def brazil_ufs() -> tuple[str, ...]:
    """Lista explícita das 27 UFs para o `<select>` do dashboard."""
    return BRAZIL_UFS


def resolve_dashboard_mode(value: str | None = None) -> DashboardMode:
    """Resolve o modo do dashboard a partir do argumento ou de `APEX_PNCP_MODE`.

    Valores: `live` (padrão) | `cache` | `sim` | `auto`.
    Atalhos: `APEX_PNCP_SIMULATE=1` força `sim` (somente offline/dev explícito).
    """
    if value is not None and value.strip():
        cleaned = value.strip().casefold()
    else:
        if _env_truthy("APEX_PNCP_SIMULATE"):
            return "sim"
        cleaned = (os.getenv("APEX_PNCP_MODE") or "live").strip().casefold()
    if cleaned in ("live", "cache", "sim", "auto"):
        return cleaned  # type: ignore[return-value]
    raise PncpError("APEX_PNCP_MODE deve ser live, cache, sim ou auto.")


def load_dashboard(
    filters: DashboardFilters,
    *,
    pncp_client: PncpClient | None = None,
    today: date | None = None,
    mode: DashboardMode | str | None = None,
    grok_client: GrokClient | None = None,
    db_cache: BiddingDbCache | None = None,
    prefer_sqlite: bool = True,
) -> DashboardResult:
    """Lista avisos: **híbrido** SQLite → PNCP live (1 pág.) → upsert.

    1. Consulta SQLite local com o termo e/ou UF (alvo <50ms).
    2. Miss / tags zeram o cache / modalidade explícita → PNCP live curto
       (região/modalidade **sem** tags no HTTP; tags só depois).
    3. Auto-persist (upsert) dos resultados live no SQLite.
    4. Falha/timeout PNCP → soft fallback SQLite + `fallback_reason` (HTTP 200).
    """
    import time as _time

    wall_start = _time.monotonic()
    if filters.status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    resolved = resolve_dashboard_mode(
        mode if isinstance(mode, str) or mode is None else str(mode)
    )
    # Busca nativa `?q=` — não re-filtrar termo em memória (só no caminho live).
    term_query = bool((filters.search or "").strip())
    if resolved == "sim":
        return _result_from_notices(
            simulated_notices(today=today),
            filters,
            today=today,
            source="sim",
            mode=resolved,
            pages_read=0,
            truncated=False,
            local_search=True,
            grok_client=grok_client,
            live_fetch=False,
            hydrated_from_live=False,
        )

    cache = db_cache if db_cache is not None else _default_db_cache()
    explicit_modality = modality_code_for(filters.modality) is not None
    # Modalidade PNCP escolhida → sempre live (cache local é enviesado a
    # Credenciamento e esconde Pregão/Dispensa reais do portal).
    if prefer_sqlite and cache is not None and not explicit_modality:
        try:
            notices = cache.query(
                search=filters.search or "",
                uf=filters.uf or "",
                ufs=_uf_list(filters.uf),
            )
        except Exception as exc:  # pragma: no cover - disk/engine guardrail
            LOGGER.warning("dashboard.sqlite_unavailable error=%s", exc)
            notices = []
        if notices:
            # Região primeiro (sem tags); tags só na montagem do resultado.
            local_result = _result_from_notices(
                notices,
                filters,
                today=today,
                source="sqlite",
                mode=resolved,
                pages_read=0,
                truncated=False,
                local_search=True,
                grok_client=grok_client,
                fallback_reason=None,
                live_fetch=False,
                hydrated_from_live=False,
                live_modality_code=None,
            )
            # Só produto: cache local é enviesado a Credenciamento. Browse
            # nacional (sem termo) ou cache fino → Pregão Eletrônico no PNCP.
            produto_needs_live = filters.offer_kind == "produto" and (
                not (filters.search or "").strip()
                or local_result.matched < _PRODUTO_CACHE_THIN_FLOOR
            )
            # Tags zeraram o pool regional do cache → sobe ao PNCP live,
            # EXCETO quando o teto de capital é o único bloqueio (há matches
            # do interesse acima do teto): aí devolvemos aviso claro, sem
            # queimar timeout no PNCP UF-only.
            interests_blocked = (
                bool(filters.interests)
                and local_result.matched == 0
                and (local_result.api_item_count or 0) > 0
            )
            capital_blocks_interest = False
            interest_above_cap = 0
            if (
                interests_blocked
                and (filters.max_value is not None or filters.min_value is not None)
            ):
                uncapped = _result_from_notices(
                    notices,
                    filters.model_copy(update={"max_value": None, "min_value": None}),
                    today=today,
                    source="sqlite",
                    mode=resolved,
                    pages_read=0,
                    truncated=False,
                    local_search=True,
                    grok_client=grok_client,
                    live_fetch=False,
                    hydrated_from_live=False,
                )
                interest_above_cap = int(uncapped.matched or 0)
                capital_blocks_interest = interest_above_cap > 0
            if capital_blocks_interest:
                cap_label = (
                    f"R$ {filters.max_value:,.2f}".replace(",", "X")
                    .replace(".", ",")
                    .replace("X", ".")
                    if filters.max_value is not None
                    else "faixa de capital"
                )
                reason = (
                    f"Nenhum edital para o interesse selecionado até {cap_label}. "
                    f"Há {interest_above_cap} edital(is) compatível(is) acima do "
                    "teto de capital — aumente ou remova o limite para ver."
                )
                LOGGER.info(
                    "dashboard.capital_blocks_interest matched_above=%s "
                    "max_value=%s interests=%s elapsed_ms=%.0f",
                    interest_above_cap,
                    filters.max_value,
                    list(filters.interests or ()),
                    (_time.monotonic() - wall_start) * 1000.0,
                )
                return local_result.model_copy(
                    update={
                        "filter_empty_reason": reason,
                        "fallback_reason": None,
                        "live_fetch": False,
                    }
                )
            if not produto_needs_live and not interests_blocked:
                LOGGER.info(
                    "dashboard.sqlite_hit matched=%s api_pool=%s interests=%s "
                    "elapsed_ms=%.0f",
                    local_result.matched,
                    local_result.api_item_count,
                    list(filters.interests or ()),
                    (_time.monotonic() - wall_start) * 1000.0,
                )
                return local_result
            LOGGER.info(
                "dashboard.escalating_live reason=%s matched=%s search=%r",
                "produto" if produto_needs_live else "interests_empty",
                local_result.matched,
                (filters.search or "")[:40],
            )
        # 0 itens no SQLite / produto fino / tags vazias → live imediato.

    client = pncp_client or PncpClient(use_cache=True)
    # Sem termo livre + interesse: injeta q= do chip (evita browse UF-only lento).
    live_filters = filters
    if not (filters.search or "").strip() and filters.interests:
        chip_q = INTEREST_LIVE_QUERIES.get(filters.interests[0])
        if chip_q:
            live_filters = filters.model_copy(update={"search": chip_q})
            LOGGER.info(
                "dashboard.interest_live_query interests=%s q=%s",
                list(filters.interests),
                chip_q,
            )
    # live / auto / cache: falha PNCP → SQLite soft (nunca SIM).
    try:
        scan = _fetch_scan(client, live_filters, today=today)
    except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
        LOGGER.warning(
            "dashboard.pncp_failure mode=%s soft_sqlite_fallback error=%s "
            "elapsed_ms=%.0f",
            resolved,
            exc,
            (_time.monotonic() - wall_start) * 1000.0,
        )
        return _soft_sqlite_fallback_result(
            cache,
            filters,
            today=today,
            mode=resolved,
            grok_client=grok_client,
            live_error=exc,
        )
    hydrated = False
    # Popula SQLite para as próximas leituras instantâneas.
    if cache is not None and scan.items:
        try:
            cache.upsert_notices(scan.items)
            hydrated = True
        except Exception as exc:  # pragma: no cover
            LOGGER.warning("dashboard.sqlite_upsert_failed error=%s", exc)
    source: DataSource = _map_scan_source(scan.source)
    result = _result_from_scan(
        scan,
        filters,
        today=today,
        source=source,
        mode=resolved,
        local_search=not term_query,
        grok_client=grok_client,
        live_fetch=True,
        hydrated_from_live=hydrated,
    )
    LOGGER.info(
        "dashboard.live_done source=%s api_items=%s matched=%s interest_matched=%s "
        "pages=%s interests=%s elapsed_ms=%.0f filter_empty=%s",
        source,
        result.api_item_count,
        result.matched,
        result.interest_matched_count,
        result.pages_read,
        list(filters.interests or ()),
        (_time.monotonic() - wall_start) * 1000.0,
        result.filter_empty_reason,
    )
    return result


def _sqlite_soft_fallback_notices(
    cache: BiddingDbCache | None,
    filters: DashboardFilters,
) -> list[BiddingNotice]:
    """Termo/UF exato no SQLite; senão best-effort fold-aware no pool local."""
    if cache is None:
        return []
    try:
        exact = cache.query(
            search=filters.search or "",
            uf=filters.uf or "",
            ufs=_uf_list(filters.uf),
        )
    except Exception as exc:  # pragma: no cover
        LOGGER.warning("dashboard.sqlite_fallback_exact_failed error=%s", exc)
        exact = []
    if exact:
        return exact

    term = (filters.search or "").strip()
    if not term:
        return []

    try:
        pool = cache.query(
            search="",
            uf=filters.uf or "",
            ufs=_uf_list(filters.uf),
            limit=_SQLITE_BEST_EFFORT_LIMIT,
        )
    except Exception as exc:  # pragma: no cover
        LOGGER.warning("dashboard.sqlite_fallback_pool_failed error=%s", exc)
        return []
    return [notice for notice in pool if matches_search(notice, term)]


def _uf_list(uf: str | None) -> list[str] | None:
    cleaned = _normalize_filter_ufs(uf or "")
    if not cleaned:
        return None
    return [part for part in cleaned.split(",") if part]


def _soft_sqlite_fallback_result(
    cache: BiddingDbCache | None,
    filters: DashboardFilters,
    *,
    today: date | None,
    mode: DashboardMode,
    grok_client: GrokClient | None,
    live_error: Exception,
) -> DashboardResult:
    """Após falha PNCP: devolve hits SQLite (ou vazio) com aviso suave — sem SIM."""
    notices = _sqlite_soft_fallback_notices(cache, filters)
    if notices:
        reason = (
            "API do PNCP indisponível no momento — exibindo dados salvos no cache."
        )
    else:
        reason = (
            "API do PNCP indisponível no momento — nenhum resultado no cache "
            "local para este filtro."
        )
    LOGGER.info(
        "dashboard.soft_sqlite_fallback hits=%s error=%s",
        len(notices),
        live_error,
    )
    return _result_from_notices(
        notices,
        filters,
        today=today,
        source="sqlite",
        mode=mode,
        pages_read=0,
        truncated=False,
        local_search=True,
        grok_client=grok_client,
        fallback_reason=reason,
        live_fetch=True,
        hydrated_from_live=False,
    )


def load_notice_detail(
    control_number: str,
    *,
    pncp_client: PncpClient | None = None,
    today: date | None = None,
    mode: DashboardMode | str | None = None,
    data_inicial: str | None = None,
    data_final: str | None = None,
    grok_client: GrokClient | None = None,
    db_cache: BiddingDbCache | None = None,
    fetch_official_items: bool = False,
) -> NoticeDetail:
    """Resolve um edital pelo número de controle para a página de detalhe.

    ``fetch_official_items=False`` (padrão): paint rápido a partir do cache
    local / índice, sem esperar ``consultar_itens`` no PNCP. Passe
    ``True`` (enrich) para arbitragem com itens oficiais.
    """
    key = unquote((control_number or "").strip())
    if not key:
        raise PncpError("control_number é obrigatório.")

    client = pncp_client or PncpClient(use_cache=True)

    indexed = get_indexed_notice(key)
    if indexed is not None:
        return serialize_notice_detail(
            indexed,
            today=today,
            source="cache",
            grok_client=grok_client,
            pncp_client=client,
            fetch_official_items=fetch_official_items,
        )

    cache = db_cache if db_cache is not None else _default_db_cache()
    if cache is not None:
        try:
            cached = cache.get_by_control(key)
        except Exception as exc:  # pragma: no cover
            LOGGER.warning("dashboard.sqlite_detail_failed error=%s", exc)
            cached = None
        if cached is not None:
            return serialize_notice_detail(
                cached,
                today=today,
                source="sqlite",
                grok_client=grok_client,
                pncp_client=client,
                fetch_official_items=fetch_official_items,
            )

    filters = DashboardFilters(
        data_inicial=(data_inicial or "").strip(),
        data_final=(data_final or "").strip(),
        search="",
        status="all",
        it_only=False,
        tamanho_pagina=10,
    )
    resolved = resolve_dashboard_mode(
        mode if isinstance(mode, str) or mode is None else str(mode)
    )

    if resolved == "sim" or key.startswith("SIM-"):
        for notice in simulated_notices(today=today):
            if notice.control_number == key:
                remember_notices([notice])
                return serialize_notice_detail(
                    notice,
                    today=today,
                    source="sim",
                    grok_client=grok_client,
                    pncp_client=client,
                    official_items=None,
                    fetch_official_items=False,
                )
        if resolved == "sim":
            raise PncpError(f"Edital não encontrado: {key}")

    try:
        # Busca nativa pelo próprio número de controle (só q — sem datas no HTTP).
        scan = client.buscar_periodo(
            sanitize_search_term(key),
            tamanho_pagina=filters.tamanho_pagina,
            data_inicio=None,
            data_fim=None,
        )
        remember_notices(scan.items)
        for notice in scan.items:
            if notice.control_number == key:
                return serialize_notice_detail(
                    notice,
                    today=today,
                    source=_map_scan_source(scan.source),
                    grok_client=grok_client,
                    pncp_client=client,
                    fetch_official_items=fetch_official_items,
                )
        # Fallback: consulta proposta (somente dataFinal no HTTP; sem dataInicial).
        # Horizonte sintético só no HTTP quando o usuário não informou data.
        scan = client.consultar_periodo(
            filters.data_final or proposta_http_data_final(today=today),
            tamanho_pagina=filters.tamanho_pagina,
            data_inicial=filters.data_inicial or None,
            max_pages=PROPOSTA_MAX_PAGES,
        )
        remember_notices(scan.items)
        for notice in scan.items:
            if notice.control_number == key:
                return serialize_notice_detail(
                    notice,
                    today=today,
                    source=_map_scan_source(scan.source),
                    grok_client=grok_client,
                    pncp_client=client,
                    fetch_official_items=fetch_official_items,
                )
    except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
        # live/auto/cache: sem swap para sim. Só mode=sim ou chave SIM-* acima.
        LOGGER.warning(
            "dashboard.detail_pncp_failure mode=%s control=%s error=%s",
            resolved,
            key,
            exc,
        )
        raise

    raise PncpError(f"Edital não encontrado: {key}")


def _pncp_search_status(status: StatusFilter) -> str:
    """Mapeia filtro do dashboard para o `status` da API de busca do PNCP."""
    if status == "closed":
        return "encerrado"
    # active / all → propostas em recebimento (padrão operacional Apex)
    return DEFAULT_SEARCH_STATUS


# Termo via `/contratacoes/proposta`: 1 página (Radar interativo ≤5s).
# Não paginar o portal `/api/search` morto antes disso.
TERM_PROPOSTA_MAX_PAGES = LIVE_PROPOSTA_MAX_PAGES


def _fetch_scan(
    client: PncpClient,
    filters: DashboardFilters,
    *,
    today: date | None = None,
) -> BiddingScan:
    """Termo → **proposta `q=` primeiro**; portal search só como 2ª via (1 página).

    Com termo (hybrid live miss):
    1. Primário: `/v1/contratacoes/proposta?q=&uf?&dataFinal=` (`tamanhoPagina` ≥ 10,
       ≤`TERM_PROPOSTA_MAX_PAGES`=1) + match local no objeto/órgão — hidrata SQLite
       sem gastar o budget em `/api/search`.
    2. Secundário opcional: **uma** chamada a `/api/search` (`buscar`, não
       `buscar_periodo`). Se conexão/vazio → **não** pagina o portal morto.
    Sem fallback SIM em live.

    UF sem keyword: **1 página** live (`LIVE_PROPOSTA_MAX_PAGES`) — sync worker
    continua usando `PROPOSTA_MAX_PAGES` fora deste caminho.
    Multi-UF: requisições paralelas (1 página/UF), merge local.
    Tags/interesses **não** entram no HTTP — só no pós-filtro.
    """
    import time as _time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    query = sanitize_search_term(filters.search)
    # PNCP HTTP aceita 1 UF; multi-UF → paralelo por UF (não dump nacional).
    uf_filter = _normalize_filter_ufs(filters.uf or "")
    uf_parts = [p for p in uf_filter.split(",") if p] if uf_filter else []
    if len(uf_parts) == 1:
        uf = uf_parts[0]
    elif len(uf_parts) > 1:
        uf = ""  # multi tratado abaixo
    else:
        uf = ""
    data_final = filters.data_final or proposta_http_data_final(today=today)
    page_size = max(int(filters.tamanho_pagina or MIN_PAGE_SIZE), MIN_PAGE_SIZE)
    # Cap de payload: 10–20 itens (MIN=10); nunca estourar o budget do Radar.
    page_size = min(page_size, 20)
    codigo_modalidade = resolve_live_modality_code(filters)
    started = _time.monotonic()

    def _one_uf_periodo(target_uf: str | None) -> BiddingScan:
        return client.consultar_periodo(
            data_final,
            q=query or "",
            uf=target_uf or None,
            tamanho_pagina=page_size,
            data_inicial=filters.data_inicial or None,
            max_pages=LIVE_PROPOSTA_MAX_PAGES,
            codigo_modalidade=codigo_modalidade,
        )

    if query:
        proposta_error: BaseException | None = None
        scan = BiddingScan(items=[], pages_read=0, source="live")
        try:
            if len(uf_parts) > 1:
                # Paralelo por UF + termo (1 página cada).
                merged: list[BiddingNotice] = []
                pages = 0
                sources: set[str] = set()
                with ThreadPoolExecutor(max_workers=min(4, len(uf_parts))) as pool:
                    futures = {
                        pool.submit(_one_uf_periodo, part): part for part in uf_parts
                    }
                    for fut in as_completed(futures):
                        part_scan = fut.result()
                        merged.extend(part_scan.items)
                        pages += part_scan.pages_read
                        sources.add(part_scan.source)
                matched = [
                    notice for notice in merged if matches_search(notice, query)
                ]
                if filters.status == "active":
                    matched = filter_active_notices(matched, today=today)
                elif filters.status == "closed":
                    matched = [
                        notice
                        for notice in matched
                        if not is_active(notice, today=today)
                    ]
                scan = BiddingScan(
                    items=matched,
                    truncated=False,
                    pages_read=pages,
                    source=(
                        "cache"
                        if sources == {"cache"}
                        else ("mixed" if len(sources) > 1 else next(iter(sources), "live"))
                    ),
                    total_records=len(matched),
                )
            else:
                scan = _proposta_term_scan(
                    client,
                    query=query,
                    uf=uf or None,
                    data_final=data_final,
                    data_inicial=filters.data_inicial or None,
                    tamanho_pagina=page_size,
                    status=filters.status,
                    today=today,
                    max_pages=TERM_PROPOSTA_MAX_PAGES,
                    codigo_modalidade=codigo_modalidade,
                )
            LOGGER.info(
                "dashboard.proposta_term_scan q=%s uf=%s api_items=%s pages=%s "
                "elapsed_ms=%.0f",
                query,
                ",".join(uf_parts) if uf_parts else uf or "",
                len(scan.items),
                scan.pages_read,
                (_time.monotonic() - started) * 1000.0,
            )
            if scan.items:
                return scan
            LOGGER.info(
                "dashboard.proposta_term_empty try_portal_once q=%s uf=%s",
                query,
                uf or "",
            )
        except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
            proposta_error = exc
            LOGGER.warning(
                "dashboard.proposta_term_failed try_portal_once q=%s uf=%s error=%s",
                query,
                uf or "",
                exc,
            )
        # Secundário: no máximo 1 página do portal — nunca buscar_periodo (evita
        # connection_fallback_cache pagina 2/3… queimando o timeout).
        try:
            portal = _portal_term_once(
                client,
                query=query,
                uf=uf or (uf_parts[0] if len(uf_parts) == 1 else None),
                tamanho_pagina=page_size,
                status=filters.status,
                today=today,
            )
            LOGGER.info(
                "dashboard.portal_term_once q=%s uf=%s api_items=%s elapsed_ms=%.0f",
                query,
                uf or "",
                len(portal.items),
                (_time.monotonic() - started) * 1000.0,
            )
            if portal.items:
                return portal
            if proposta_error is not None:
                raise proposta_error
            return scan if scan.pages_read else portal
        except (PncpRateLimitError, PncpConnectionError, PncpError) as portal_exc:
            if proposta_error is not None:
                raise portal_exc from proposta_error
            raise

    # UF-only / multi-UF / browse sem termo: 1 página live (paralelo se multi).
    if len(uf_parts) > 1:
        merged_items: list[BiddingNotice] = []
        pages_read = 0
        sources_m: set[str] = set()
        with ThreadPoolExecutor(max_workers=min(4, len(uf_parts))) as pool:
            futures = {pool.submit(_one_uf_periodo, part): part for part in uf_parts}
            for fut in as_completed(futures):
                part = futures[fut]
                try:
                    part_scan = fut.result()
                except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
                    LOGGER.warning(
                        "dashboard.multi_uf_part_failed uf=%s error=%s", part, exc
                    )
                    continue
                merged_items.extend(part_scan.items)
                pages_read += part_scan.pages_read
                sources_m.add(part_scan.source)
        LOGGER.info(
            "dashboard.multi_uf_scan ufs=%s api_items=%s pages=%s elapsed_ms=%.0f",
            ",".join(uf_parts),
            len(merged_items),
            pages_read,
            (_time.monotonic() - started) * 1000.0,
        )
        return BiddingScan(
            items=merged_items,
            truncated=False,
            pages_read=max(1, pages_read),
            source=(
                "cache"
                if sources_m == {"cache"}
                else ("mixed" if len(sources_m) > 1 else next(iter(sources_m), "live"))
            ),
            total_records=len(merged_items),
        )

    scan = client.consultar_periodo(
        data_final,
        q="",
        uf=uf or None,
        tamanho_pagina=page_size,
        data_inicial=filters.data_inicial or None,
        max_pages=LIVE_PROPOSTA_MAX_PAGES,
        codigo_modalidade=codigo_modalidade,
    )
    LOGGER.info(
        "dashboard.uf_only_scan uf=%s api_items=%s pages=%s elapsed_ms=%.0f",
        uf or "BR",
        len(scan.items),
        scan.pages_read,
        (_time.monotonic() - started) * 1000.0,
    )
    return scan


def _proposta_term_scan(
    client: PncpClient,
    *,
    query: str,
    uf: str | None,
    data_final: str,
    data_inicial: str | None,
    tamanho_pagina: int,
    status: StatusFilter,
    today: date | None,
    max_pages: int = TERM_PROPOSTA_MAX_PAGES,
    codigo_modalidade: int | None = None,
) -> BiddingScan:
    """Primário: `/contratacoes/proposta` com `q=` + match local do termo."""
    scan = client.consultar_periodo(
        data_final,
        q=query,
        uf=uf,
        tamanho_pagina=tamanho_pagina,
        data_inicial=data_inicial,
        max_pages=max(1, int(max_pages)),
        codigo_modalidade=codigo_modalidade,
    )
    matched = [notice for notice in scan.items if matches_search(notice, query)]
    if status == "active":
        matched = filter_active_notices(matched, today=today)
    elif status == "closed":
        matched = [notice for notice in matched if not is_active(notice, today=today)]
    LOGGER.info(
        "dashboard.proposta_term_scan q=%s uf=%s scanned=%s matched=%s pages=%s",
        query,
        uf or "",
        len(scan.items),
        len(matched),
        scan.pages_read,
    )
    return BiddingScan(
        items=matched,
        truncated=scan.truncated,
        pages_read=scan.pages_read,
        source=scan.source if scan.source in ("live", "cache", "mixed") else "live",
        total_records=len(matched),
    )


def _portal_term_once(
    client: PncpClient,
    *,
    query: str,
    uf: str | None,
    tamanho_pagina: int,
    status: StatusFilter,
    today: date | None,
) -> BiddingScan:
    """Secundário: uma única página `/api/search` — sem paginação profunda."""
    page = client.buscar(
        query,
        pagina=1,
        tamanho_pagina=tamanho_pagina,
        status=_pncp_search_status(status),
        data_inicio=None,
        data_fim=None,
        uf=uf,
        somente_ativas=status == "active",
        today=today,
    )
    matched = [notice for notice in page.items if matches_search(notice, query)]
    if not matched and page.items:
        matched = list(page.items)
    LOGGER.info(
        "dashboard.portal_term_once q=%s uf=%s matched=%s",
        query,
        uf or "",
        len(matched),
    )
    return BiddingScan(
        items=matched,
        truncated=page.remaining_pages > 0,
        pages_read=1,
        source=page.source if page.source in ("live", "cache", "mixed") else "live",
        total_records=len(matched),
    )


def _map_scan_source(raw: str) -> DataSource:
    if raw == "cache":
        return "cache"
    return "live"


def _result_from_scan(
    scan: BiddingScan,
    filters: DashboardFilters,
    *,
    today: date | None,
    source: DataSource,
    mode: DashboardMode,
    fallback_reason: str | None = None,
    local_search: bool = True,
    grok_client: GrokClient | None = None,
    live_fetch: bool = False,
    hydrated_from_live: bool = False,
    live_modality_code: int | None = None,
) -> DashboardResult:
    return _result_from_notices(
        scan.items,
        filters,
        today=today,
        source=source,
        mode=mode,
        pages_read=scan.pages_read,
        truncated=scan.truncated,
        fallback_reason=fallback_reason,
        local_search=local_search,
        grok_client=grok_client,
        live_fetch=live_fetch,
        hydrated_from_live=hydrated_from_live,
        live_modality_code=live_modality_code,
    )


def _result_from_notices(
    notices: list[BiddingNotice],
    filters: DashboardFilters,
    *,
    today: date | None,
    source: DataSource,
    mode: DashboardMode,
    pages_read: int,
    truncated: bool,
    fallback_reason: str | None = None,
    local_search: bool = True,
    grok_client: GrokClient | None = None,
    live_fetch: bool = False,
    hydrated_from_live: bool = False,
    live_modality_code: int | None = None,
) -> DashboardResult:
    remember_notices(notices)
    # 1) Região / modalidade / termo / valor — SEM tags de interesse.
    base_filters = filters.model_copy(update={"interests": ()})
    regional = apply_dashboard_filters(
        notices,
        base_filters,
        today=today,
        local_search=local_search,
    )
    api_item_count = len(regional)
    # Contagens do pool bruto (antes de kind/modalidade) para o subtítulo do feed.
    pool_for_counts = [
        notice
        for notice in apply_dashboard_filters(
            notices,
            filters.model_copy(
                update={"offer_kind": "all", "modality": "all", "interests": ()}
            ),
            today=today,
            local_search=local_search,
        )
    ]
    # UFs / municípios disponíveis a partir do pool pré-filtro geo
    # (após status/search; sem UF nem município nem tags).
    pre_geo = [
        notice
        for notice in apply_dashboard_filters(
            notices,
            filters.model_copy(
                update={"uf": "", "municipality": "", "interests": ()}
            ),
            today=today,
            local_search=local_search,
        )
    ]
    # 2) Normalização de tags (interesses) sobre o pool regional.
    if filters.interests:
        matched = [
            notice
            for notice in regional
            if _matches_interests(notice, filters.interests)
        ]
    else:
        matched = list(regional)
    interest_matched_count = len(matched) if filters.interests else None
    filter_empty_reason: str | None = None
    if filters.interests and api_item_count > 0 and not matched:
        filter_empty_reason = (
            "Nenhum edital encontrado para estes filtros específicos "
            "(interesse/tag sem match no objeto)."
        )
        LOGGER.info(
            "dashboard.interest_filter_empty api_items=%s interests=%s",
            api_item_count,
            list(filters.interests),
        )
    matched = sort_notices(matched, filters.sort)
    rows = [
        serialize_notice(item, today=today, grok_client=grok_client)
        for item in matched
    ]
    applied_code = (
        live_modality_code
        if live_modality_code is not None
        else (resolve_live_modality_code(filters) if live_fetch else None)
    )
    LOGGER.info(
        "dashboard.filter_diag source=%s scanned=%s api_items=%s "
        "interest_matched=%s final_matched=%s interests=%s",
        source,
        len(notices),
        api_item_count,
        interest_matched_count,
        len(rows),
        list(filters.interests or ()),
    )
    return DashboardResult(
        items=rows,
        scanned=len(notices),
        matched=len(rows),
        truncated=truncated,
        pages_read=pages_read,
        filters=filters,
        source=source,
        mode=mode,
        fallback_reason=fallback_reason,
        metrics=build_metrics(matched, today=today),
        available_ufs=available_ufs(pre_geo),
        available_municipalities=available_municipalities(pre_geo),
        live_fetch=live_fetch,
        hydrated_from_live=hydrated_from_live,
        kind_counts=count_offer_kinds(pool_for_counts),
        modality_counts=count_modalities(pool_for_counts),
        live_modality_code=applied_code,
        api_item_count=api_item_count,
        interest_matched_count=interest_matched_count,
        filter_empty_reason=filter_empty_reason,
    )


def _env_truthy(name: str) -> bool:
    return (os.getenv(name) or "").strip().casefold() in ("1", "true", "yes", "on")


def _default_db_cache() -> BiddingDbCache | None:
    """Abre o SQLite padrão; retorna None se desabilitado via env."""
    if _env_truthy("APEX_BIDDING_DB_DISABLE"):
        return None
    try:
        return BiddingDbCache()
    except Exception as exc:  # pragma: no cover
        LOGGER.warning("dashboard.sqlite_init_failed error=%s", exc)
        return None


def parse_dashboard_date(value: str | None) -> str:
    """Aceita YYYYMMDD, YYYY-MM-DD ou DD/MM/AAAA (UI BR) → YYYYMMDD (ou "")."""
    from src.modules.bidding.pncp_client import format_pncp_date

    text = (value or "").strip()
    if not text:
        return ""
    if len(text) == 8 and text.isdigit():
        return format_pncp_date(text)
    # ISO YYYY-MM-DD (não confundir com DD/MM/AAAA)
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        year_s, month_s, day_s = text.split("-")
        if year_s.isdigit() and month_s.isdigit() and day_s.isdigit():
            try:
                parsed = date(int(year_s), int(month_s), int(day_s))
            except ValueError as exc:
                raise PncpError(
                    "Datas devem estar no formato DD/MM/AAAA ou YYYYMMDD."
                ) from exc
            return parsed.strftime("%Y%m%d")
    # DD/MM/AAAA ou D/M/AAAA
    parts = text.split("/")
    if len(parts) == 3:
        day_s, month_s, year_s = (p.strip() for p in parts)
        if (
            day_s.isdigit()
            and month_s.isdigit()
            and year_s.isdigit()
            and len(year_s) == 4
        ):
            try:
                parsed = date(int(year_s), int(month_s), int(day_s))
            except ValueError as exc:
                raise PncpError(
                    "Datas devem estar no formato DD/MM/AAAA ou YYYYMMDD."
                ) from exc
            return parsed.strftime("%Y%m%d")
    raise PncpError("Datas devem estar no formato DD/MM/AAAA ou YYYYMMDD.")


def parse_dashboard_filters(
    *,
    data_inicial: str,
    data_final: str,
    search: str = "",
    status: str = "active",
    uf: str = "",
    municipality: str = "",
    it_only: bool | str = False,
    tamanho_pagina: int | str = 10,
    min_value: str | Decimal | None = None,
    max_value: str | Decimal | None = None,
    sort: str = "close_asc",
    offer_kind: str = "all",
    modality: str = "all",
    interests: str | list[str] | tuple[str, ...] | None = None,
) -> DashboardFilters:
    """Normaliza query params HTTP em DashboardFilters."""
    cleaned_status = (status or "active").strip().casefold()
    if cleaned_status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    cleaned_sort = (sort or "close_asc").strip().casefold()
    if cleaned_sort not in ("close_asc", "close_desc", "value_desc", "value_asc"):
        raise PncpError(
            "sort deve ser close_asc, close_desc, value_desc ou value_asc."
        )
    cleaned_kind = (offer_kind or "all").strip().casefold()
    if cleaned_kind in ("ambos", "tudo", "*", ""):
        cleaned_kind = "all"
    if cleaned_kind not in ("all", "produto", "servico"):
        raise PncpError("offer_kind deve ser all, produto ou servico.")
    cleaned_modality = normalize_modality_filter(modality)
    if (modality or "").strip() and cleaned_modality == "all":
        raw_mod = (modality or "").strip().casefold()
        if raw_mod not in ("", "all", "*", "todas", "tudo"):
            raise PncpError(
                "modality deve ser all, pregao_eletronico, dispensa, "
                "credenciamento ou concorrencia_eletronica."
            )
    if isinstance(it_only, str):
        cleaned_it = it_only.strip().casefold()
        if cleaned_it in ("", "0", "false", "no", "off"):
            it_flag = False
        elif cleaned_it in ("1", "true", "yes", "on"):
            it_flag = True
        else:
            it_flag = False
    else:
        it_flag = bool(it_only)
    try:
        page_size = int(tamanho_pagina)
    except (TypeError, ValueError) as exc:
        raise PncpError("tamanho_pagina deve ser um inteiro.") from exc
    cleaned_uf = _normalize_filter_ufs(uf)
    cleaned_muni = (municipality or "").strip()
    if cleaned_muni.casefold() in ("all", "*", "todas", "todos"):
        cleaned_muni = ""
    parsed_min = _optional_money(min_value, field="min_value")
    parsed_max = _optional_money(max_value, field="max_value")
    if (
        parsed_min is not None
        and parsed_max is not None
        and parsed_min > parsed_max
    ):
        raise PncpError("min_value não pode ser maior que max_value.")
    interest_keys: list[str] = []
    if isinstance(interests, (list, tuple)):
        raw_parts = [str(part) for part in interests]
    else:
        raw_parts = (str(interests or "")).replace(";", ",").split(",")
    seen_i: set[str] = set()
    for part in raw_parts:
        key = part.strip().casefold()
        # Aliases UI → chave canônica do motor de tags.
        if key in ("ti", "tic", "informatica", "informática", "tecnologia"):
            key = "tecnologia"
        elif key in ("obras", "engenharia"):
            key = "obra"
        elif key in ("veiculos", "veículos", "frota"):
            key = "veiculo"
        elif key in ("saúde",):
            key = "saude"
        elif key in ("serviços", "servico", "serviço"):
            key = "servicos"
        if key and key not in seen_i:
            seen_i.add(key)
            interest_keys.append(key)
    return DashboardFilters(
        data_inicial=parse_dashboard_date(data_inicial),
        data_final=parse_dashboard_date(data_final),
        search=sanitize_search_term(search),
        status=cleaned_status,  # type: ignore[arg-type]
        uf=cleaned_uf,
        municipality=cleaned_muni,
        it_only=it_flag,
        tamanho_pagina=page_size,
        min_value=parsed_min,
        max_value=parsed_max,
        sort=cleaned_sort,  # type: ignore[arg-type]
        offer_kind=cleaned_kind,  # type: ignore[arg-type]
        modality=cleaned_modality,
        interests=tuple(interest_keys),
    )


def _normalize_filter_ufs(uf: str) -> str:
    """Normaliza UF / lista CSV. BR/ALL → '' (nacional). Preserva multi-UF ordenada."""
    raw = (uf or "").strip().upper()
    if not raw or raw in ("ALL", "*", "BR", "BRASIL", "NATIONAL"):
        return ""
    parts: list[str] = []
    for part in raw.replace(";", ",").split(","):
        code = part.strip().upper()
        if not code:
            continue
        if code in ("ALL", "*", "BR", "BRASIL", "NATIONAL"):
            return ""
        if code not in parts:
            parts.append(code)
    return ",".join(parts)


def primary_uf(uf: str) -> str:
    """Primeira UF da lista (live PNCP aceita uma UF por request)."""
    cleaned = _normalize_filter_ufs(uf)
    if not cleaned:
        return ""
    return cleaned.split(",")[0]


def _optional_money(value: str | Decimal | None, *, field: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    cleaned = str(value).strip().replace("R$", "").replace(" ", "")
    if not cleaned:
        return None
    # Aceita "1.234,56" (pt-BR), "1234,56" ou "1234.56"
    if "," in cleaned and "." in cleaned:
        normalized = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        normalized = cleaned.replace(",", ".")
    else:
        normalized = cleaned
    try:
        amount = Decimal(normalized)
    except (InvalidOperation, ValueError) as exc:
        raise PncpError(f"{field} deve ser um valor monetário válido.") from exc
    if amount < 0:
        raise PncpError(f"{field} não pode ser negativo.")
    return amount


# Horizonte só para HTTP `/contratacoes/proposta` quando o user não digitou data.
# NÃO pré-preenche a UI nem força filtro em memória.
PROPOSTA_HTTP_HORIZON_DAYS = 60


def default_date_window(*, today: date | None = None) -> tuple[str, str]:
    """Janela padrão da UI/API: Data Inicial e Data Final **vazias**.

    Datas só entram no filtro em memória se o usuário digitar. Lista ativa
    ainda usa status/`somente_ativas`. `today` mantido por compat de call sites.
    """
    _ = today
    return "", ""


def proposta_http_data_final(*, today: date | None = None) -> str:
    """dataFinal sintético (hoje+60d) só para a rota PNCP de propostas sem q."""
    current = today or datetime.now(BRASILIA).date()
    end = current + timedelta(days=PROPOSTA_HTTP_HORIZON_DAYS)
    return end.strftime("%Y%m%d")


def optional_date_window(
    data_inicial: str,
    data_final: str,
) -> tuple[date, date] | None:
    """Resolve janela local só quando há data explícita do usuário.

    Retorna ``None`` se ambos vazios → caller **não** aplica overlaps_window.
    Um lado vazio = sem limite naquele extremo (não inventa +60d).
    """
    from src.modules.bidding.pncp_client import format_pncp_date

    start_raw = (data_inicial or "").strip()
    end_raw = (data_final or "").strip()
    if not start_raw and not end_raw:
        return None
    if start_raw and end_raw:
        return window_bounds(start_raw, end_raw)
    if start_raw:
        start = datetime.strptime(format_pncp_date(start_raw), "%Y%m%d").date()
        end = date.max
    else:
        start = date(2000, 1, 1)
        end = datetime.strptime(format_pncp_date(end_raw), "%Y%m%d").date()
    if start > end:
        raise PncpError("dataInicial não pode ser posterior a dataFinal.")
    return start, end


def _fmt_dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(BRASILIA).isoformat(timespec="minutes")
