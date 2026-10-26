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
    parse_pncp_reference,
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
SortMode = Literal["close_asc", "value_desc"]
DataSource = Literal["live", "cache", "sim", "sqlite"]
DashboardMode = Literal["live", "cache", "sim", "auto"]

# Tokens curtos dos atalhos do Radar — evita timeout PNCP em queries longas.
# Mantidos em sync com `data-q` em `src/core/static/dashboard.html`.
CATEGORY_CHIP_QUERIES: dict[str, str] = {
    "Tecnologia & TI": "tecnologia",
    "Obras & Engenharia": "obra",
    "Veículos & Autopeças": "veiculo",
    "Saúde & Insumos": "saude",
    "Serviços Gerais": "servicos",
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
    # True when live results were upserted into SQLite during this request.
    hydrated_from_live: bool = False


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
    # Metadados do dossiê SQLite (PDF TR) — pintura offline-first.
    pdf_analyzed: bool = False
    pdf_attachment_title: str = ""
    pdf_error: str | None = None
    dossier_source: str = ""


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


def sort_notices(
    notices: list[BiddingNotice],
    sort: SortMode,
) -> list[BiddingNotice]:
    """Ordena por encerramento (urgentes primeiro) ou valor estimado (maior primeiro)."""
    items = list(notices)
    if sort == "value_desc":

        def value_key(notice: BiddingNotice) -> tuple:
            value = notice.estimated_value
            if value is None:
                return (1, Decimal("0"))
            return (0, -value)

        items.sort(key=value_key)
        return items

    # close_asc — mais urgentes (menor data de encerramento) primeiro
    def close_key(notice: BiddingNotice) -> tuple:
        close_at = notice.proposal_close_at
        if close_at is None:
            return (1, datetime.max.replace(tzinfo=BRASILIA))
        return (0, close_at)

    items.sort(key=close_key)
    return items


def encode_control_path_segment(control_number: str) -> str:
    """Codifica o número de controle para path HTTP.

    O controle PNCP contém ``/`` (ano). ``%2F`` no path é rejeitado/decodificado
    por vários proxies — trocamos ``/`` por ``@`` (seguro em path).
    """
    from urllib.parse import quote

    cleaned = (control_number or "").strip().replace("/", "@")
    return quote(cleaned, safe="@")


def decode_control_path_segment(raw: str) -> str:
    """Inverso de ``encode_control_path_segment``."""
    text = unquote((raw or "").strip())
    return text.replace("@", "/")


def detail_path_for(control_number: str) -> str:
    return f"/bidding/{encode_control_path_segment(control_number)}"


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


def serialize_notice(
    notice: BiddingNotice,
    *,
    today: date | None = None,
    grok_client: GrokClient | None = None,
    include_object: bool = False,
) -> DashboardRow:
    status = notice_status(notice, today=today)
    value: str | None = None
    if notice.estimated_value is not None:
        value = f"{notice.estimated_value:.2f}"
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
    skip_market_quotes: bool = True,
    allow_pncp_items: bool = True,
    db_cache: BiddingDbCache | None = None,
    prefer_dossier_arbitration: bool = True,
) -> NoticeDetail:
    """Serializa o dossiê.

    Por padrão ``skip_market_quotes=True``: metadados + margem preliminar
    (fallback 70%) pintam na hora; o cliente busca cotações em
    ``/api/bids/<id>/quotes``.

    Com ``allow_pncp_items=False`` (offline-first), itens vêm só do SQLite —
    nunca chama a API pública do PNCP nesta pintura.
    """
    status = notice_status(notice, today=today)
    value: str | None = None
    if notice.estimated_value is not None:
        value = f"{notice.estimated_value:.2f}"
    summary = summarize_object(notice.object_text, grok_client=grok_client)

    cache = db_cache if db_cache is not None else _default_db_cache()
    dossier = _safe_dossier(cache, notice.control_number)
    dossier_source = "sqlite" if dossier else ""

    items = official_items
    if items is None and arbitration is None:
        items = _load_official_items(
            notice.control_number,
            pncp_client=pncp_client if allow_pncp_items else None,
            db_cache=cache,
            allow_pncp=allow_pncp_items,
            dossier=dossier,
        )

    panel_dict: dict | None = None
    if arbitration is not None:
        panel_dict = panel_to_dict(arbitration)
    elif (
        prefer_dossier_arbitration
        and skip_market_quotes
        and isinstance(dossier, dict)
        and isinstance(dossier.get("arbitration"), dict)
        and (dossier["arbitration"].get("line_items") or [])
    ):
        # Pintura instantânea com arbitragem já gravada pelo Copiloto/quotes.
        panel_dict = dict(dossier["arbitration"])
        panel_dict["quotes_pending"] = True
        dossier_source = "sqlite"
    else:
        panel = build_arbitration_panel(
            notice,
            official_items=items,
            skip_market_quotes=skip_market_quotes,
        )
        panel_dict = panel_to_dict(panel)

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

    pdf_analyzed = bool(dossier.get("pdf_analyzed")) if dossier else False
    pdf_title = str(dossier.get("pdf_attachment_title") or "") if dossier else ""
    pdf_error = dossier.get("pdf_error") if dossier else None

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
        proposal_open_at=_fmt_dt(notice.proposal_open_at),
        proposal_close_at=_fmt_dt(notice.proposal_close_at),
        seconds_remaining=countdown["seconds_remaining"],  # type: ignore[arg-type]
        countdown_label=str(countdown["countdown_label"] or ""),
        source_url=source_url,
        matched_terms=notice.matched_terms,
        detail_path=detail_path_for(notice.control_number),
        source=source,
        arbitration=panel_dict or {},
        distance_km=logistics["distance_km"],  # type: ignore[arg-type]
        low_logistics_cost=bool(logistics["low_logistics_cost"]),
        logistics_badge=str(logistics["logistics_badge"] or ""),
        pdf_analyzed=pdf_analyzed,
        pdf_attachment_title=pdf_title,
        pdf_error=str(pdf_error) if pdf_error else None,
        dossier_source=dossier_source,
    )


def _safe_dossier(
    cache: BiddingDbCache | None, control_number: str
) -> dict | None:
    if cache is None:
        return None
    try:
        return cache.get_edital_dossier(control_number)
    except Exception as exc:  # pragma: no cover
        LOGGER.debug(
            "dashboard.dossier_read_skip control=%s error=%s",
            control_number,
            exc,
        )
        return None


def _items_from_dossier(dossier: dict | None) -> list[PncpLotItem] | None:
    if not dossier:
        return None
    raw_items = dossier.get("official_items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return None
    try:
        parsed = [
            PncpLotItem.model_validate(row)
            for row in raw_items
            if isinstance(row, dict)
        ]
    except Exception as exc:  # pragma: no cover
        LOGGER.debug("dashboard.dossier_items_invalid error=%s", exc)
        return None
    return parsed or None


def _load_official_items(
    control_number: str,
    *,
    pncp_client: PncpClient | None = None,
    db_cache: BiddingDbCache | None = None,
    allow_pncp: bool = True,
    dossier: dict | None = None,
) -> list[PncpLotItem] | None:
    """Itens oficiais: dossiê SQLite primeiro; PNCP só se ``allow_pncp`` e faltar."""
    cache = db_cache if db_cache is not None else _default_db_cache()
    if dossier is None:
        dossier = _safe_dossier(cache, control_number)
    local_items = _items_from_dossier(dossier)
    if local_items:
        return local_items

    if not allow_pncp:
        return None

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
        selected.append(notice)
    return selected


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
        if notice.estimated_value is not None:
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
    """Lista avisos: **híbrido** SQLite → PNCP live → upsert.

    1. Consulta SQLite local com o termo e/ou UF (alvo <50ms).
    2. Se a consulta local devolver **0 itens** → chamada **imediata** ao PNCP
       oficial (`?q=`±`uf` sem datas no HTTP; UF-only → proposta paginada).
    3. Auto-persist (upsert) dos resultados live no SQLite.
    4. Resposta com `source` (`sqlite`|`live`) + `live_fetch` /
       `hydrated_from_live` quando o passo 2 rodou.

    `live`/`auto`: **nunca** caem para mocks `sim`. `sim` só via env/`mode=`.
    Falha PNCP após cache miss → soft fallback SQLite (termo / best-effort
    fold-aware); se o cache não tiver nada útil → lista vazia com
    `fallback_reason` (HTTP 200), sem 502 e sem SIM.
    """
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
    if prefer_sqlite and cache is not None:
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
            # Hit local para o termo/UF (ou pool completo sem escopo). Sem rede.
            return _result_from_notices(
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
            )
        # 0 itens no SQLite para este termo/UF (ou DB vazio) → live imediato.

    client = pncp_client or PncpClient(use_cache=True)
    # live / auto / cache: falha PNCP → SQLite soft (nunca SIM).
    try:
        scan = _fetch_scan(client, filters, today=today)
    except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
        LOGGER.warning(
            "dashboard.pncp_failure mode=%s soft_sqlite_fallback error=%s",
            resolved,
            exc,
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
    return _result_from_scan(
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
            "PNCP indisponível ou timeout — exibindo resultados do cache local."
        )
    else:
        reason = (
            "PNCP indisponível ou timeout — nenhum resultado no cache local "
            "para este filtro."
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
    skip_market_quotes: bool = True,
    local_only: bool = False,
) -> NoticeDetail:
    """Resolve um edital pelo número de controle para a página de detalhe.

    ``skip_market_quotes`` default True — pintura rápida com margem preliminar.
    ``local_only=True`` (padrão da API de dossiê): lê índice/SQLite/dossiê e
    **nunca** chama o PNCP — evita «Tempo esgotado ao consultar o PNCP».
    """
    key = unquote((control_number or "").strip())
    if not key:
        raise PncpError("control_number é obrigatório.")

    cache = db_cache if db_cache is not None else _default_db_cache()
    allow_pncp = not local_only

    def _serialize_local(
        notice: BiddingNotice, *, source: DataSource
    ) -> NoticeDetail:
        return serialize_notice_detail(
            notice,
            today=today,
            source=source,
            grok_client=grok_client,
            pncp_client=pncp_client if allow_pncp else None,
            skip_market_quotes=skip_market_quotes,
            allow_pncp_items=allow_pncp,
            db_cache=cache,
            prefer_dossier_arbitration=True,
        )

    indexed = get_indexed_notice(key)
    if indexed is not None:
        return _serialize_local(indexed, source="cache")

    if cache is not None:
        try:
            cached = cache.get_by_control(key)
        except Exception as exc:  # pragma: no cover
            LOGGER.warning("dashboard.sqlite_detail_failed error=%s", exc)
            cached = None
        if cached is not None:
            return _serialize_local(cached, source="sqlite")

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
                    pncp_client=None,
                    official_items=None,
                    skip_market_quotes=skip_market_quotes,
                    allow_pncp_items=False,
                    db_cache=cache,
                )
        if resolved == "sim" or local_only:
            raise PncpError(f"Edital não encontrado: {key}")

    if local_only:
        raise PncpError(
            f"Edital não encontrado no cache local: {key}. "
            "Processe-o na Análise de Edital ou aguarde a sincronização."
        )

    client = pncp_client or PncpClient(use_cache=True)
    try:
        # Caminho direto do Copiloto: compra oficial com fallback /api/search.
        if parse_control_number(key) is not None or parse_pncp_reference(key) is not None:
            try:
                direct = client.resolver_contratacao(key)
                remember_notices([direct])
                if cache is not None:
                    try:
                        cache.upsert_notices([direct])
                    except Exception as exc:  # pragma: no cover
                        LOGGER.debug("dashboard.detail_upsert_skip error=%s", exc)
                return serialize_notice_detail(
                    direct,
                    today=today,
                    source="live",
                    grok_client=grok_client,
                    pncp_client=client,
                    skip_market_quotes=skip_market_quotes,
                    allow_pncp_items=True,
                    db_cache=cache,
                )
            except PncpError as exc:
                LOGGER.info(
                    "dashboard.detail_resolver_miss control=%s error=%s",
                    key,
                    exc,
                )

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
                    skip_market_quotes=skip_market_quotes,
                    allow_pncp_items=True,
                    db_cache=cache,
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
                    skip_market_quotes=skip_market_quotes,
                    allow_pncp_items=True,
                    db_cache=cache,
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


def _resolve_notice_local(
    control_number: str,
    *,
    db_cache: BiddingDbCache | None = None,
    today: date | None = None,
    mode: DashboardMode | str | None = None,
) -> BiddingNotice | None:
    """Resolve notice só de índice/SQLite/SIM — sem rede."""
    key = unquote((control_number or "").strip())
    if not key:
        return None
    indexed = get_indexed_notice(key)
    if indexed is not None:
        return indexed
    cache = db_cache if db_cache is not None else _default_db_cache()
    if cache is not None:
        try:
            cached = cache.get_by_control(key)
        except Exception:  # pragma: no cover
            cached = None
        if cached is not None:
            return cached
    resolved = resolve_dashboard_mode(
        mode if isinstance(mode, str) or mode is None else str(mode)
    )
    if resolved == "sim" or key.startswith("SIM-"):
        for notice in simulated_notices(today=today):
            if notice.control_number == key:
                return notice
    return None


def load_notice_quotes(
    control_number: str,
    *,
    pncp_client: PncpClient | None = None,
    today: date | None = None,
    mode: DashboardMode | str | None = None,
    data_inicial: str | None = None,
    data_final: str | None = None,
    grok_client: GrokClient | None = None,
    db_cache: BiddingDbCache | None = None,
) -> dict:
    """Cotações de mercado locais (fetch parcial assíncrono do dossiê).

    Offline-first: resolve o edital e os itens oficiais só do cache/SQLite,
    aplica ``market_pricing`` (catálogo/Serper) e grava a arbitragem no dossiê.
    Não chama o PNCP — evita timeout na atualização de R$ Mercado.
    """
    del pncp_client, data_inicial, data_final  # API estável; rede intencionalmente off.
    cache = db_cache if db_cache is not None else _default_db_cache()
    notice = _resolve_notice_local(
        control_number, db_cache=cache, today=today, mode=mode
    )
    if notice is None:
        raise PncpError(
            f"Edital não encontrado no cache local: {control_number}. "
            "Sem consulta ao PNCP neste endpoint."
        )

    dossier = _safe_dossier(cache, notice.control_number)
    items = _items_from_dossier(dossier)
    panel = build_arbitration_panel(
        notice,
        official_items=items,
        skip_market_quotes=False,
    )
    arbitration = panel_to_dict(panel)

    # Persiste arbitragem recalculada para a próxima pintura instantânea.
    if cache is not None:
        try:
            cache.save_edital_dossier(
                notice.control_number,
                official_items=(
                    [item.model_dump(mode="json") for item in items]
                    if items
                    else None
                ),
                arbitration=arbitration,
            )
        except Exception as exc:  # pragma: no cover
            LOGGER.debug("dashboard.quotes_dossier_persist_skip error=%s", exc)

    return {
        "ok": True,
        "control_number": notice.control_number,
        "quotes_ready": True,
        "quotes_pending": bool(arbitration.get("quotes_pending")),
        "has_proportional_estimates": bool(
            arbitration.get("has_proportional_estimates")
        ),
        "arbitration": arbitration,
        "source": "sqlite" if dossier or cache else "cache",
        "dossier_source": "sqlite" if dossier else "local",
    }


def _pncp_search_status(status: StatusFilter) -> str:
    """Mapeia filtro do dashboard para o `status` da API de busca do PNCP."""
    if status == "closed":
        return "encerrado"
    # active / all → propostas em recebimento (padrão operacional Apex)
    return DEFAULT_SEARCH_STATUS


# Termo via `/contratacoes/proposta`: 1 página basta para hidratar SQLite (~11–30s).
# Não paginar o portal `/api/search` morto antes disso.
TERM_PROPOSTA_MAX_PAGES = 1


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

    UF sem keyword: pagina proposta (sem q) até `PROPOSTA_MAX_PAGES`.
    Datas/valores do form ficam como filtro secundário em memória.
    """
    query = sanitize_search_term(filters.search)
    # PNCP HTTP aceita 1 UF; multi-UF → nacional no live + filtro local matches_uf.
    uf_filter = _normalize_filter_ufs(filters.uf or "")
    uf_parts = [p for p in uf_filter.split(",") if p] if uf_filter else []
    if len(uf_parts) == 1:
        uf = uf_parts[0]
    else:
        uf = ""  # nacional / multi — filtra em memória
    data_final = filters.data_final or proposta_http_data_final(today=today)
    page_size = max(int(filters.tamanho_pagina or MIN_PAGE_SIZE), MIN_PAGE_SIZE)
    if query:
        proposta_error: BaseException | None = None
        scan = BiddingScan(items=[], pages_read=0, source="live")
        try:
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
                uf=uf or None,
                tamanho_pagina=page_size,
                status=filters.status,
                today=today,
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
    # UF-only ou browse sem termo: proposta pública (dataFinal obrigatória; sem dataInicial).
    return client.consultar_periodo(
        data_final,
        q="",
        uf=uf or None,
        tamanho_pagina=page_size,
        data_inicial=filters.data_inicial or None,
        max_pages=PROPOSTA_MAX_PAGES,
    )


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
) -> BiddingScan:
    """Primário: `/contratacoes/proposta` com `q=` + match local do termo."""
    scan = client.consultar_periodo(
        data_final,
        q=query,
        uf=uf,
        tamanho_pagina=tamanho_pagina,
        data_inicial=data_inicial,
        max_pages=max(1, int(max_pages)),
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
) -> DashboardResult:
    remember_notices(notices)
    # UFs / municípios disponíveis a partir do pool pré-filtro geo
    # (após TI/status/search; sem UF nem município).
    pre_geo = [
        notice
        for notice in apply_dashboard_filters(
            notices,
            filters.model_copy(update={"uf": "", "municipality": ""}),
            today=today,
            local_search=local_search,
        )
    ]
    matched = apply_dashboard_filters(
        notices,
        filters,
        today=today,
        local_search=local_search,
    )
    matched = sort_notices(matched, filters.sort)
    rows = [
        serialize_notice(item, today=today, grok_client=grok_client)
        for item in matched
    ]
    # Métricas sobre o volume completo da varredura profunda (todas as páginas
    # lidas), já filtrado — não só a primeira página da API.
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
) -> DashboardFilters:
    """Normaliza query params HTTP em DashboardFilters."""
    cleaned_status = (status or "active").strip().casefold()
    if cleaned_status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    cleaned_sort = (sort or "close_asc").strip().casefold()
    if cleaned_sort not in ("close_asc", "value_desc"):
        raise PncpError(
            "sort deve ser close_asc (encerramento) ou value_desc (valor)."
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
