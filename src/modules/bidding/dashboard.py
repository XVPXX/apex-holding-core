"""Listagem e filtros de licitações para o dashboard web."""

from __future__ import annotations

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
    PncpClient,
    PncpError,
    window_bounds,
)

StatusFilter = Literal["all", "active", "closed"]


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
) -> list[BiddingNotice]:
    """Aplica escopo TI (opcional), status e busca sobre a lista já lida do PNCP."""
    start, end = window_bounds(filters.data_inicial, filters.data_final)
    if filters.it_only:
        pool = filter_it_opportunities(notices, start=start, end=end, today=today)
    else:
        pool = list(notices)
    selected: list[BiddingNotice] = []
    for notice in pool:
        if not matches_status(notice, filters.status, today=today):
            continue
        if not matches_search(notice, filters.search):
            continue
        selected.append(notice)
    return selected


def load_dashboard(
    filters: DashboardFilters,
    *,
    pncp_client: PncpClient | None = None,
    today: date | None = None,
) -> DashboardResult:
    """Consulta o PNCP e devolve linhas filtradas para a UI."""
    if filters.status not in ("all", "active", "closed"):
        raise PncpError("status deve ser all, active ou closed.")
    client = pncp_client or PncpClient()
    scan = client.consultar_periodo(
        filters.data_inicial,
        filters.data_final,
        tamanho_pagina=filters.tamanho_pagina,
    )
    matched = apply_dashboard_filters(scan.items, filters, today=today)
    rows = [serialize_notice(item, today=today) for item in matched]
    return DashboardResult(
        items=rows,
        scanned=len(scan.items),
        matched=len(rows),
        truncated=scan.truncated,
        pages_read=scan.pages_read,
        filters=filters,
    )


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
