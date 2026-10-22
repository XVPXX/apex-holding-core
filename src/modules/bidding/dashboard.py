"""Listagem e filtros de licitações para o dashboard web."""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.filters import (
    filter_it_opportunities,
    fold_text,
    is_active,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BiddingNotice,
    BiddingScan,
    PncpClient,
    PncpConnectionError,
    PncpError,
    PncpRateLimitError,
    simulated_notices,
    window_bounds,
)

LOGGER = logging.getLogger("src.modules.bidding.dashboard")

StatusFilter = Literal["all", "active", "closed"]
DataSource = Literal["live", "cache", "sim"]
DashboardMode = Literal["live", "cache", "sim", "auto"]


class DashboardFilters(BaseModel):
    """Critérios de consulta do dashboard."""

    model_config = ConfigDict(frozen=True)

    data_inicial: str
    data_final: str
    search: str = ""
    status: StatusFilter = "all"
    it_only: bool = True
    tamanho_pagina: int = 10


class DashboardRow(BaseModel):
    """Linha normalizada para a tabela do dashboard."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    object_text: str
    agency_name: str
    uf: str
    modality_name: str
    status_name: str
    status: StatusFilter
    estimated_value: str | None = None
    proposal_open_at: str | None = None
    proposal_close_at: str | None = None
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)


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


def serialize_notice(
    notice: BiddingNotice,
    *,
    today: date | None = None,
) -> DashboardRow:
    status = notice_status(notice, today=today)
    value: str | None = None
    if notice.estimated_value is not None:
        value = f"{notice.estimated_value:.2f}"
    return DashboardRow(
        control_number=notice.control_number,
        object_text=notice.object_text,
        agency_name=notice.agency_name,
        uf=notice.uf,
        modality_name=notice.modality_name,
        status_name=notice.status_name or status,
        status=status,
        estimated_value=value,
        proposal_open_at=_fmt_dt(notice.proposal_open_at),
        proposal_close_at=_fmt_dt(notice.proposal_close_at),
        source_url=notice.source_url,
        matched_terms=notice.matched_terms,
    )


def apply_dashboard_filters(
    notices: list[BiddingNotice],
    filters: DashboardFilters,
    *,
    today: date | None = None,
    local_search: bool = True,
) -> list[BiddingNotice]:
    """Aplica escopo TI (opcional), status e, se pedido, busca local.

    Quando a listagem veio da busca nativa `?q=`, use `local_search=False`
    para não re-filtrar o termo no cliente.
    """
    start, end = window_bounds(filters.data_inicial, filters.data_final)
    if filters.it_only:
        pool = filter_it_opportunities(notices, start=start, end=end, today=today)
    else:
        pool = list(notices)
    selected: list[BiddingNotice] = []
    for notice in pool:
        if not matches_status(notice, filters.status, today=today):
            continue
        if local_search and not matches_search(notice, filters.search):
            continue
        selected.append(notice)
    return selected


def resolve_dashboard_mode(value: str | None = None) -> DashboardMode:
    """Resolve o modo do dashboard a partir do argumento ou de `APEX_PNCP_MODE`.

    Valores: `live` | `cache` | `sim` | `auto` (padrão).
    Atalhos: `APEX_PNCP_SIMULATE=1` força `sim`.
    """
    if value is not None and value.strip():
        cleaned = value.strip().casefold()
    else:
        if _env_truthy("APEX_PNCP_SIMULATE"):
            return "sim"
        cleaned = (os.getenv("APEX_PNCP_MODE") or "auto").strip().casefold()
    if cleaned in ("live", "cache", "sim", "auto"):
        return cleaned  # type: ignore[return-value]
    raise PncpError("APEX_PNCP_MODE deve ser live, cache, sim ou auto.")


def load_dashboard(
    filters: DashboardFilters,
    *,
    pncp_client: PncpClient | None = None,
    today: date | None = None,
    mode: DashboardMode | str | None = None,
) -> DashboardResult:
    """Consulta o PNCP (ou cache/sim) e devolve linhas filtradas para a UI.

    Com `filters.search` preenchido, usa a busca nativa do portal (`?q=`).
    Sem termo, mantém a varredura por período de propostas abertas.

    Em `auto`/`live`, falhas de conexão ou HTTP 429 após retries caem para
    cache do cliente (se houver) e, por fim, para dados simulados locais.
    """
    if filters.status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    resolved = resolve_dashboard_mode(
        mode if isinstance(mode, str) or mode is None else str(mode)
    )
    native_query = bool((filters.search or "").strip())
    if resolved == "sim":
        return _result_from_notices(
            simulated_notices(today=today),
            filters,
            today=today,
            source="sim",
            mode=resolved,
            pages_read=0,
            truncated=False,
            # Em sim o filtro textual continua local.
            local_search=True,
        )

    client = pncp_client or PncpClient(use_cache=True)
    if resolved == "cache":
        try:
            scan = _fetch_scan(client, filters)
        except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
            LOGGER.warning("dashboard.cache_mode_fallback_sim error=%s", exc)
            return _result_from_notices(
                simulated_notices(today=today),
                filters,
                today=today,
                source="sim",
                mode=resolved,
                pages_read=0,
                truncated=False,
                fallback_reason=str(exc),
                local_search=True,
            )
        source: DataSource = "cache" if scan.source in ("cache", "mixed") else "live"
        return _result_from_scan(
            scan,
            filters,
            today=today,
            source=source,
            mode=resolved,
            local_search=not native_query,
        )

    # live / auto
    try:
        scan = _fetch_scan(client, filters)
    except (PncpRateLimitError, PncpConnectionError) as exc:
        if resolved == "live" and not _env_truthy("APEX_PNCP_FALLBACK"):
            raise
        LOGGER.warning("dashboard.auto_fallback_sim error=%s", exc)
        return _result_from_notices(
            simulated_notices(today=today),
            filters,
            today=today,
            source="sim",
            mode=resolved,
            pages_read=0,
            truncated=False,
            fallback_reason=str(exc),
            local_search=True,
        )
    source = _map_scan_source(scan.source)
    return _result_from_scan(
        scan,
        filters,
        today=today,
        source=source,
        mode=resolved,
        local_search=not native_query,
    )


def _fetch_scan(client: PncpClient, filters: DashboardFilters) -> BiddingScan:
    """Busca nativa `q` quando há termo; senão varre propostas do período."""
    query = (filters.search or "").strip()
    if query:
        return client.buscar_periodo(
            query,
            tamanho_pagina=filters.tamanho_pagina,
            data_inicio=filters.data_inicial,
            data_fim=filters.data_final,
        )
    return client.consultar_periodo(
        filters.data_inicial,
        filters.data_final,
        tamanho_pagina=filters.tamanho_pagina,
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
) -> DashboardResult:
    matched = apply_dashboard_filters(
        notices,
        filters,
        today=today,
        local_search=local_search,
    )
    rows = [serialize_notice(item, today=today) for item in matched]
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
    )


def _env_truthy(name: str) -> bool:
    return (os.getenv(name) or "").strip().casefold() in ("1", "true", "yes", "on")


def parse_dashboard_filters(
    *,
    data_inicial: str,
    data_final: str,
    search: str = "",
    status: str = "all",
    it_only: bool | str = True,
    tamanho_pagina: int | str = 10,
) -> DashboardFilters:
    """Normaliza query params HTTP em DashboardFilters."""
    cleaned_status = (status or "all").strip().casefold()
    if cleaned_status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    if isinstance(it_only, str):
        it_flag = it_only.strip().casefold() not in ("0", "false", "no", "off")
    else:
        it_flag = bool(it_only)
    try:
        page_size = int(tamanho_pagina)
    except (TypeError, ValueError) as exc:
        raise PncpError("tamanho_pagina deve ser um inteiro.") from exc
    return DashboardFilters(
        data_inicial=(data_inicial or "").strip(),
        data_final=(data_final or "").strip(),
        search=(search or "").strip(),
        status=cleaned_status,  # type: ignore[arg-type]
        it_only=it_flag,
        tamanho_pagina=page_size,
    )


def default_date_window(*, today: date | None = None) -> tuple[str, str]:
    """Janela padrão: últimos 21 dias até hoje (Brasília)."""
    current = today or datetime.now(BRASILIA).date()
    start = current.fromordinal(current.toordinal() - 20)
    return start.strftime("%Y%m%d"), current.strftime("%Y%m%d")


def _fmt_dt(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(BRASILIA).isoformat(timespec="minutes")
