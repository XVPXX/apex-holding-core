"""Cliente da API oficial de consulta do PNCP para propostas abertas."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import requests
from pydantic import BaseModel, ConfigDict, Field

PROPOSTA_URL = "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta"
MIN_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
BRASILIA = timezone(timedelta(hours=-3))


class PncpError(RuntimeError):
    """A consulta ao PNCP não pôde ser concluída."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PncpConnectionError(PncpError):
    """Falha de conexão com o servidor público do PNCP."""


class BiddingNotice(BaseModel):
    """Contratação normalizada a partir do retorno do PNCP."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    object_text: str = ""
    complementary_info: str = ""
    estimated_value: Decimal | None = None
    proposal_open_at: datetime | None = None
    proposal_close_at: datetime | None = None
    status_name: str = ""
    modality_name: str = ""
    agency_name: str = ""
    uf: str = ""
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)


class BiddingScan(BaseModel):
    """Resultado de uma varredura paginada."""

    model_config = ConfigDict(frozen=True)

    items: list[BiddingNotice]
    truncated: bool = False
    pages_read: int = 0


class BiddingPage(BaseModel):
    """Uma página da consulta de propostas abertas."""

    model_config = ConfigDict(frozen=True)

    items: list[BiddingNotice]
    page: int
    page_size: int
    total_records: int = 0
    total_pages: int = 0
    remaining_pages: int = 0
    empty: bool = False


def format_pncp_date(value: str) -> str:
    """Aceita somente AAAAMMDD e devolve a mesma forma canônica."""
    text = (value or "").strip()
    if len(text) != 8 or not text.isdigit():
        raise PncpError("dataInicial e dataFinal devem estar no formato YYYYMMDD.")
    try:
        parsed = datetime.strptime(text, "%Y%m%d").date()
    except ValueError as exc:
        raise PncpError("dataInicial ou dataFinal não é uma data válida.") from exc
    return parsed.strftime("%Y%m%d")


class PncpClient:
    """Consulta contratações com recebimento de propostas em aberto."""

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        timeout: float = 30.0,
        max_pages: int = 20,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout
        self._max_pages = max_pages

    def consultar_propostas(
        self,
        data_inicial: str,
        data_final: str,
        *,
        pagina: int = 1,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        codigo_modalidade: int | None = None,
    ) -> BiddingPage:
        """Busca uma página. Datas seguem YYYYMMDD; página começa em 1."""
        params = self._params(
            data_inicial,
            data_final,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
        )
        payload = self._get(params)
        if payload is None:
            return BiddingPage(items=[], page=pagina, page_size=tamanho_pagina, empty=True)
        return parse_bidding_page(payload, page=pagina, page_size=tamanho_pagina)

    def consultar_periodo(
        self,
        data_inicial: str,
        data_final: str,
        *,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        codigo_modalidade: int | None = None,
    ) -> BiddingScan:
        """Percorre as páginas do período, com teto para não sobrecarregar o PNCP."""
        first = self.consultar_propostas(
            data_inicial,
            data_final,
            pagina=1,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
        )
        items = list(first.items)
        pages_read = 1
        last_page = min(first.total_pages, self._max_pages) if first.total_pages else 1
        for pagina in range(2, last_page + 1):
            page = self.consultar_propostas(
                data_inicial,
                data_final,
                pagina=pagina,
                tamanho_pagina=tamanho_pagina,
                codigo_modalidade=codigo_modalidade,
            )
            items.extend(page.items)
            pages_read += 1
            if page.remaining_pages <= 0:
                break
        return BiddingScan(
            items=items,
            truncated=first.total_pages > pages_read,
            pages_read=pages_read,
        )

    def _params(
        self,
        data_inicial: str,
        data_final: str,
        *,
        pagina: int,
        tamanho_pagina: int,
        codigo_modalidade: int | None,
    ) -> dict[str, str | int]:
        inicial = format_pncp_date(data_inicial)
        final = format_pncp_date(data_final)
        if inicial > final:
            raise PncpError("dataInicial não pode ser posterior a dataFinal.")
        if pagina < 1:
            raise PncpError("pagina deve ser um inteiro maior ou igual a 1.")
        if not MIN_PAGE_SIZE <= tamanho_pagina <= MAX_PAGE_SIZE:
            raise PncpError(
                f"tamanhoPagina deve estar entre {MIN_PAGE_SIZE} e {MAX_PAGE_SIZE}."
            )
        params: dict[str, str | int] = {
            "dataInicial": inicial,
            "dataFinal": final,
            "pagina": pagina,
            "tamanhoPagina": tamanho_pagina,
        }
        if codigo_modalidade is not None:
            params["codigoModalidadeContratacao"] = codigo_modalidade
        return params

    def _get(self, params: dict[str, str | int]) -> dict | None:
        try:
            response = self._session.get(
                PROPOSTA_URL,
                params=params,
                timeout=self._timeout,
                headers={"Accept": "application/json"},
            )
        except requests.Timeout as exc:
            raise PncpConnectionError("Tempo esgotado ao consultar o PNCP.") from exc
        except requests.ConnectionError as exc:
            raise PncpConnectionError(
                "Falha de conexão com o servidor público do PNCP."
            ) from exc
        except requests.RequestException as exc:
            raise PncpConnectionError("Falha de rede ao consultar o PNCP.") from exc

        if response.status_code == 204 or not response.content:
            return None
        if response.status_code != 200:
            raise PncpError(
                f"PNCP recusou a consulta (HTTP {response.status_code}).",
                status_code=response.status_code,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise PncpError(
                f"PNCP devolveu um corpo inválido (HTTP {response.status_code}).",
                status_code=response.status_code,
            ) from exc
        if not isinstance(body, dict):
            raise PncpError("PNCP devolveu um JSON inesperado.")
        return body


def parse_bidding_page(payload: dict, *, page: int, page_size: int) -> BiddingPage:
    raw_items = payload.get("data")
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise PncpError("PNCP devolveu a lista de contratações em formato inválido.")
    items = [parse_notice(item) for item in raw_items if isinstance(item, dict)]
    return BiddingPage(
        items=items,
        page=_as_int(payload.get("numeroPagina"), default=page),
        page_size=page_size,
        total_records=_as_int(payload.get("totalRegistros")),
        total_pages=_as_int(payload.get("totalPaginas")),
        remaining_pages=_as_int(payload.get("paginasRestantes")),
        empty=bool(payload.get("empty")),
    )


def parse_notice(item: dict) -> BiddingNotice:
    agency = item.get("orgaoEntidade") if isinstance(item.get("orgaoEntidade"), dict) else {}
    unit = item.get("unidadeOrgao") if isinstance(item.get("unidadeOrgao"), dict) else {}
    return BiddingNotice(
        control_number=str(item.get("numeroControlePNCP") or "").strip(),
        object_text=str(item.get("objetoCompra") or "").strip(),
        complementary_info=str(item.get("informacaoComplementar") or "").strip(),
        estimated_value=_as_decimal(item.get("valorTotalEstimado")),
        proposal_open_at=_as_datetime(item.get("dataAberturaProposta")),
        proposal_close_at=_as_datetime(item.get("dataEncerramentoProposta")),
        status_name=str(item.get("situacaoCompraNome") or "").strip(),
        modality_name=str(item.get("modalidadeNome") or "").strip(),
        agency_name=str(agency.get("razaoSocial") or "").strip(),
        uf=str(unit.get("ufSigla") or "").strip(),
        source_url=str(item.get("linkSistemaOrigem") or "").strip(),
    )


def _as_int(value: object, *, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _as_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=BRASILIA)
    return parsed.astimezone(BRASILIA)


def window_bounds(data_inicial: str, data_final: str) -> tuple[date, date]:
    start = datetime.strptime(format_pncp_date(data_inicial), "%Y%m%d").date()
    end = datetime.strptime(format_pncp_date(data_final), "%Y%m%d").date()
    if start > end:
        raise PncpError("dataInicial não pode ser posterior a dataFinal.")
    return start, end
