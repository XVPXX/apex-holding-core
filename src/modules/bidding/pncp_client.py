"""Cliente da API oficial de consulta do PNCP para propostas abertas."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

import requests
from pydantic import BaseModel, ConfigDict, Field

PROPOSTA_URL = "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta"
SEARCH_URL = "https://pncp.gov.br/api/search/"
MIN_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
BRASILIA = timezone(timedelta(hours=-3))

DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_CAP_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300
DEFAULT_HTTP_TIMEOUT = 30.0
DEFAULT_SEARCH_STATUS = "recebendo_proposta"
DEFAULT_SEARCH_DOC_TYPE = "edital"
# Varredura profunda na busca nativa do portal (`?q=`): até 5 páginas.
DEEP_QUERY_MAX_PAGES = 5
# UF-only / browse em `/contratacoes/proposta`: até 10 páginas (cap anti-loop).
# Suficiente para agregar avisos ativos por UF sem paginar a API infinitamente.
PROPOSTA_MAX_PAGES = 10

# 27 UFs brasileiras (estados + DF) — fonte canônica para o select do dashboard.
BRAZIL_UFS: tuple[str, ...] = (
    "AC",
    "AL",
    "AP",
    "AM",
    "BA",
    "CE",
    "DF",
    "ES",
    "GO",
    "MA",
    "MT",
    "MS",
    "MG",
    "PA",
    "PB",
    "PR",
    "PE",
    "PI",
    "RJ",
    "RN",
    "RS",
    "RO",
    "RR",
    "SC",
    "SP",
    "SE",
    "TO",
)

LOGGER = logging.getLogger("src.modules.bidding.pncp_client")
SleepFn = Callable[[float], None]


class PncpError(RuntimeError):
    """A consulta ao PNCP não pôde ser concluída."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PncpConnectionError(PncpError):
    """Falha de conexão com o servidor público do PNCP."""


class PncpRateLimitError(PncpError):
    """PNCP respondeu HTTP 429 após esgotar as tentativas com backoff."""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        status_code: int = 429,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after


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
    municipality: str = ""
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)


class BiddingScan(BaseModel):
    """Resultado de uma varredura paginada."""

    model_config = ConfigDict(frozen=True)

    items: list[BiddingNotice]
    truncated: bool = False
    pages_read: int = 0
    source: str = "live"
    total_records: int = 0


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
    source: str = "live"


class PncpResponseCache:
    """Cache temporário em disco para respostas JSON do PNCP (reduz carga / 429)."""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else default_cache_dir()
        self.ttl_seconds = (
            DEFAULT_CACHE_TTL_SECONDS if ttl_seconds is None else float(ttl_seconds)
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, url: str, params: dict[str, str | int]) -> dict | None:
        path = self._path_for(url, params)
        if not path.is_file():
            return None
        try:
            age = time.time() - path.stat().st_mtime
            if age > self.ttl_seconds:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(payload, dict):
            return None
        return payload

    def put(self, url: str, params: dict[str, str | int], payload: dict) -> None:
        path = self._path_for(url, params)
        try:
            path.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
        except OSError as exc:
            LOGGER.warning("pncp.cache_write_failed path=%s error=%s", path, exc)

    def clear(self) -> None:
        for path in self.cache_dir.glob("*.json"):
            try:
                path.unlink()
            except OSError:
                continue

    def _path_for(self, url: str, params: dict[str, str | int]) -> Path:
        digest = hashlib.sha256(
            json.dumps(
                {"url": url, "params": params},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return self.cache_dir / f"{digest}.json"


def default_cache_dir() -> Path:
    """Diretório de cache: `PNCP_CACHE_DIR` ou `<tmp>/apex-holding-pncp-cache`."""
    configured = (os.getenv("PNCP_CACHE_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(os.getenv("TMPDIR") or "/tmp") / "apex-holding-pncp-cache"


def cache_ttl_from_env() -> float:
    raw = (os.getenv("PNCP_CACHE_TTL_SECONDS") or "").strip()
    if not raw:
        return float(DEFAULT_CACHE_TTL_SECONDS)
    try:
        value = float(raw)
    except ValueError:
        return float(DEFAULT_CACHE_TTL_SECONDS)
    return max(0.0, value)


def parse_retry_after(header_value: str | None, *, now: float | None = None) -> float | None:
    """Interpreta Retry-After (segundos ou HTTP-date). Retorna segundos a aguardar."""
    if header_value is None:
        return None
    text = str(header_value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
        if seconds < 0:
            return None
        return seconds
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    reference = time.time() if now is None else now
    delay = when.timestamp() - reference
    return max(0.0, delay)


def compute_backoff_seconds(
    attempt: int,
    *,
    base: float = DEFAULT_BACKOFF_BASE_SECONDS,
    cap: float = DEFAULT_BACKOFF_CAP_SECONDS,
    retry_after: float | None = None,
) -> float:
    """Backoff exponencial com teto; Retry-After prevalece quando maior."""
    expo = min(cap, base * (2**max(0, attempt)))
    if retry_after is None:
        return expo
    return min(cap, max(expo, retry_after))


def format_pncp_date(value: str) -> str:
    """Aceita somente AAAAMMDD e devolve a mesma forma canônica."""
    text = (value or "").strip()
    if len(text) != 8 or not text.isdigit():
        raise PncpError("Datas PNCP devem estar no formato YYYYMMDD.")
    try:
        parsed = datetime.strptime(text, "%Y%m%d").date()
    except ValueError as exc:
        raise PncpError("Data PNCP inválida (use YYYYMMDD).") from exc
    return parsed.strftime("%Y%m%d")


def sanitize_search_term(q: str) -> str:
    """Normaliza termo de busca nativa: strip, lower, colapsa espaços."""
    return " ".join((q or "").strip().lower().split())


def normalize_uf(uf: str | None) -> str:
    """Normaliza sigla de UF; rejeita valores fora das 27 UFs quando informados."""
    cleaned = (uf or "").strip().upper()
    if not cleaned:
        return ""
    if cleaned not in BRAZIL_UFS:
        raise PncpError(f"UF inválida: {cleaned}. Use uma das 27 siglas brasileiras.")
    return cleaned


class PncpClient:
    """Consulta contratações com recebimento de propostas em aberto."""

    def __init__(
        self,
        session: requests.Session | None = None,
        *,
        timeout: float = DEFAULT_HTTP_TIMEOUT,
        max_pages: int = PROPOSTA_MAX_PAGES,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_cap: float = DEFAULT_BACKOFF_CAP_SECONDS,
        cache: PncpResponseCache | None = None,
        use_cache: bool = True,
        sleeper: SleepFn | None = None,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = float(timeout)
        self._max_pages = max_pages
        self._max_retries = max(0, int(max_retries))
        self._backoff_base = float(backoff_base)
        self._backoff_cap = float(backoff_cap)
        self._use_cache = use_cache
        self._cache = cache if cache is not None else (
            PncpResponseCache(ttl_seconds=cache_ttl_from_env()) if use_cache else None
        )
        self._sleeper: SleepFn = sleeper or time.sleep

    def consultar_propostas(
        self,
        data_final: str,
        *,
        q: str = "",
        uf: str | None = None,
        pagina: int = 1,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        codigo_modalidade: int | None = None,
    ) -> BiddingPage:
        """Busca uma página em `/v1/contratacoes/proposta`.

        Envia somente `dataFinal`, `uf` e `q` (mais paginação). **Não** envia
        `dataInicial` — a API pública rejeita com HTTP 400 e esvazia buscas.
        """
        params = self._proposta_params(
            data_final,
            q=q,
            uf=uf,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
        )
        payload, source = self._get(PROPOSTA_URL, params)
        if payload is None:
            return BiddingPage(
                items=[],
                page=pagina,
                page_size=tamanho_pagina,
                empty=True,
                source=source,
            )
        page = parse_bidding_page(payload, page=pagina, page_size=tamanho_pagina)
        return page.model_copy(update={"source": source})

    def consultar_periodo(
        self,
        data_final: str,
        *,
        q: str = "",
        uf: str | None = None,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        codigo_modalidade: int | None = None,
        # Compat: data_inicial é ignorada no HTTP (mantida só para call sites legados).
        data_inicial: str | None = None,
        max_pages: int | None = None,
    ) -> BiddingScan:
        """Percorre as páginas de `/contratacoes/proposta` (sem `dataInicial` no HTTP).

        Cap padrão: `self._max_pages` (default `PROPOSTA_MAX_PAGES`=10) — agrega
        avisos ativos por UF/termo sem loop infinito na API pública.
        """
        _ = data_inicial  # legado / filtro local no orquestrador — não vai ao PNCP
        page_cap = self._max_pages if max_pages is None else max(1, int(max_pages))
        first = self.consultar_propostas(
            data_final,
            q=q,
            uf=uf,
            pagina=1,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
        )
        return self._walk_pages(
            first,
            fetch_page=lambda pagina: self.consultar_propostas(
                data_final,
                q=q,
                uf=uf,
                pagina=pagina,
                tamanho_pagina=tamanho_pagina,
                codigo_modalidade=codigo_modalidade,
            ),
            max_pages=page_cap,
        )

    def buscar(
        self,
        q: str = "",
        *,
        pagina: int = 1,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        status: str = DEFAULT_SEARCH_STATUS,
        tipos_documento: str = DEFAULT_SEARCH_DOC_TYPE,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        uf: str | None = None,
        somente_ativas: bool = True,
        today: date | None = None,
    ) -> BiddingPage:
        """Busca nativa do portal via `?q=` e/ou `&uf=` (filtro no HTTP, não só local).

        Com termo (`q`), a URL leva **somente** `q` + `uf` opcional (+ paginação/
        status). Datas **não** vão ao PNCP nesse modo — filtro de datas é
        secundário no cliente após o retorno (evita 400 / vazio por formato).

        Por padrão usa `status=recebendo_proposta` e mantém só editais com
        data de encerramento de propostas >= hoje (`somente_ativas`).
        """
        params = self._search_params(
            q,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
            status=status,
            tipos_documento=tipos_documento,
            data_inicio=data_inicio,
            data_fim=data_fim,
            uf=uf,
        )
        payload, source = self._get(SEARCH_URL, params)
        if payload is None:
            return BiddingPage(
                items=[],
                page=pagina,
                page_size=tamanho_pagina,
                empty=True,
                source=source,
            )
        page = parse_search_page(
            payload,
            page=pagina,
            page_size=tamanho_pagina,
            query=str(params.get("q") or ""),
        )
        if somente_ativas:
            active_items = filter_active_notices(page.items, today=today)
            page = page.model_copy(
                update={"items": active_items, "empty": not active_items}
            )
        return page.model_copy(update={"source": source})

    def buscar_periodo(
        self,
        q: str = "",
        *,
        tamanho_pagina: int = MIN_PAGE_SIZE,
        status: str = DEFAULT_SEARCH_STATUS,
        tipos_documento: str = DEFAULT_SEARCH_DOC_TYPE,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        uf: str | None = None,
        max_pages: int | None = None,
        somente_ativas: bool = True,
        today: date | None = None,
    ) -> BiddingScan:
        """Percorre até `DEEP_QUERY_MAX_PAGES` (padrão) da busca nativa `q` e/ou `uf`."""
        page_cap = DEEP_QUERY_MAX_PAGES if max_pages is None else max(1, int(max_pages))
        first = self.buscar(
            q,
            pagina=1,
            tamanho_pagina=tamanho_pagina,
            status=status,
            tipos_documento=tipos_documento,
            data_inicio=data_inicio,
            data_fim=data_fim,
            uf=uf,
            somente_ativas=somente_ativas,
            today=today,
        )
        return self._walk_pages(
            first,
            fetch_page=lambda pagina: self.buscar(
                q,
                pagina=pagina,
                tamanho_pagina=tamanho_pagina,
                status=status,
                tipos_documento=tipos_documento,
                data_inicio=data_inicio,
                data_fim=data_fim,
                uf=uf,
                somente_ativas=somente_ativas,
                today=today,
            ),
            max_pages=page_cap,
        )

    def _walk_pages(
        self,
        first: BiddingPage,
        *,
        fetch_page: Callable[[int], BiddingPage],
        max_pages: int | None = None,
    ) -> BiddingScan:
        page_cap = self._max_pages if max_pages is None else max(1, int(max_pages))
        items = list(first.items)
        pages_read = 1
        sources = {first.source}
        last_page = min(first.total_pages, page_cap) if first.total_pages else 1
        for pagina in range(2, last_page + 1):
            page = fetch_page(pagina)
            items.extend(page.items)
            pages_read += 1
            sources.add(page.source)
            if page.remaining_pages <= 0:
                break
        source = "cache" if sources == {"cache"} else (
            "mixed" if len(sources) > 1 else next(iter(sources))
        )
        return BiddingScan(
            items=items,
            truncated=first.total_pages > pages_read,
            pages_read=pages_read,
            source=source,
            total_records=first.total_records,
        )

    def _proposta_params(
        self,
        data_final: str,
        *,
        q: str,
        uf: str | None,
        pagina: int,
        tamanho_pagina: int,
        codigo_modalidade: int | None,
    ) -> dict[str, str | int]:
        """Params HTTP de `/contratacoes/proposta`: dataFinal + uf + q (+ paginação).

        `dataInicial` é omitida de propósito — causa 400 no PNCP.
        """
        final = format_pncp_date(data_final)
        self._validate_pagination(pagina, tamanho_pagina)
        params: dict[str, str | int] = {
            "dataFinal": final,
            "pagina": pagina,
            "tamanhoPagina": tamanho_pagina,
        }
        query = (q or "").strip()
        if query:
            params["q"] = query
        cleaned_uf = normalize_uf(uf)
        if cleaned_uf:
            params["uf"] = cleaned_uf
        if codigo_modalidade is not None:
            params["codigoModalidadeContratacao"] = codigo_modalidade
        return params

    def _search_params(
        self,
        q: str,
        *,
        pagina: int,
        tamanho_pagina: int,
        status: str,
        tipos_documento: str,
        data_inicio: str | None,
        data_fim: str | None,
        uf: str | None,
    ) -> dict[str, str | int]:
        query = sanitize_search_term(q)
        cleaned_uf = normalize_uf(uf) if (uf or "").strip() else ""
        if not query and not cleaned_uf:
            raise PncpError(
                "Informe q (termo) e/ou uf para a busca nativa do PNCP."
            )
        self._validate_pagination(pagina, tamanho_pagina)
        cleaned_status = (status or DEFAULT_SEARCH_STATUS).strip() or DEFAULT_SEARCH_STATUS
        params: dict[str, str | int] = {
            "status": cleaned_status,
            "pagina": pagina,
            "tam_pagina": tamanho_pagina,
            "tipos_documento": (tipos_documento or DEFAULT_SEARCH_DOC_TYPE).strip()
            or DEFAULT_SEARCH_DOC_TYPE,
            "ordenacao": "-data",
        }
        if query:
            params["q"] = query
        if cleaned_uf:
            # Filtro de UF no HTTP da API pública (`&uf=MG`), não só no cliente.
            params["uf"] = cleaned_uf
        # Com termo de busca: NUNCA enviar datas (clash de formato → 400/vazio).
        # Sem termo (UF-only): datas opcionais, estritamente YYYYMMDD se presentes.
        if not query:
            if data_inicio:
                params["data_inicio"] = format_pncp_date(data_inicio)
            if data_fim:
                params["data_fim"] = format_pncp_date(data_fim)
            if (
                "data_inicio" in params
                and "data_fim" in params
                and params["data_inicio"] > params["data_fim"]
            ):
                raise PncpError("data_inicio não pode ser posterior a data_fim.")
        return params

    @staticmethod
    def _validate_pagination(pagina: int, tamanho_pagina: int) -> None:
        if pagina < 1:
            raise PncpError("pagina deve ser um inteiro maior ou igual a 1.")
        if not MIN_PAGE_SIZE <= tamanho_pagina <= MAX_PAGE_SIZE:
            raise PncpError(
                f"tamanhoPagina deve estar entre {MIN_PAGE_SIZE} e {MAX_PAGE_SIZE}."
            )

    def _get(self, url: str, params: dict[str, str | int]) -> tuple[dict | None, str]:
        """GET com cache read-through, retries e backoff em HTTP 429."""
        last_retry_after: float | None = None
        attempts = self._max_retries + 1
        for attempt in range(attempts):
            try:
                response = self._session.get(
                    url,
                    params=params,
                    timeout=self._timeout,
                    headers={"Accept": "application/json"},
                )
            except requests.Timeout as exc:
                raise PncpConnectionError("Tempo esgotado ao consultar o PNCP.") from exc
            except requests.ConnectionError as exc:
                cached = self._cached_payload(url, params)
                if cached is not None:
                    LOGGER.warning("pncp.connection_fallback_cache url=%s params=%s", url, params)
                    return cached, "cache"
                raise PncpConnectionError(
                    "Falha de conexão com o servidor público do PNCP."
                ) from exc
            except requests.RequestException as exc:
                raise PncpConnectionError("Falha de rede ao consultar o PNCP.") from exc

            if response.status_code == 429:
                last_retry_after = parse_retry_after(
                    response.headers.get("Retry-After")
                    if hasattr(response, "headers")
                    else None
                )
                if attempt >= self._max_retries:
                    break
                delay = compute_backoff_seconds(
                    attempt,
                    base=self._backoff_base,
                    cap=self._backoff_cap,
                    retry_after=last_retry_after,
                )
                LOGGER.warning(
                    "pncp.rate_limited attempt=%s/%s sleep=%.2fs retry_after=%s",
                    attempt + 1,
                    attempts,
                    delay,
                    last_retry_after,
                )
                self._sleeper(delay)
                continue

            if response.status_code == 204 or not response.content:
                return None, "live"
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
            self._store_cache(url, params, body)
            return body, "live"

        cached = self._cached_payload(url, params)
        if cached is not None:
            LOGGER.warning("pncp.rate_limit_fallback_cache url=%s params=%s", url, params)
            return cached, "cache"
        raise PncpRateLimitError(
            "PNCP limitou a taxa de consultas (HTTP 429).",
            retry_after=last_retry_after,
        )

    def _cached_payload(self, url: str, params: dict[str, str | int]) -> dict | None:
        if not self._use_cache or self._cache is None:
            return None
        return self._cache.get(url, params)

    def _store_cache(self, url: str, params: dict[str, str | int], payload: dict) -> None:
        if not self._use_cache or self._cache is None:
            return
        self._cache.put(url, params, payload)


def filter_active_notices(
    notices: list[BiddingNotice],
    *,
    today: date | None = None,
) -> list[BiddingNotice]:
    """Mantém editais com encerramento de propostas >= hoje (ativos)."""
    current = today or datetime.now(BRASILIA).date()
    active: list[BiddingNotice] = []
    for notice in notices:
        if notice.proposal_close_at is None:
            active.append(notice)
            continue
        if notice.proposal_close_at.date() >= current:
            active.append(notice)
    return active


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


def _municipality_from_payload(item: dict, unit: dict | None = None) -> str:
    """Extrai município de campos comuns do PNCP (consulta ou search)."""
    unit = unit or {}
    for key in (
        "municipioNome",
        "municipio_nome",
        "nomeMunicipio",
        "municipio",
        "cidade",
    ):
        raw = unit.get(key) if key in unit else item.get(key)
        text = str(raw or "").strip()
        if text:
            return text
    return ""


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
        municipality=_municipality_from_payload(item, unit),
        source_url=str(item.get("linkSistemaOrigem") or "").strip(),
    )


def parse_search_page(
    payload: dict,
    *,
    page: int,
    page_size: int,
    query: str = "",
) -> BiddingPage:
    """Normaliza o JSON de `api/search` (items/total) para BiddingPage."""
    raw_items = payload.get("items")
    if raw_items is None:
        raw_items = payload.get("data")
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise PncpError("PNCP search devolveu a lista de contratações em formato inválido.")
    items = [
        parse_search_notice(item, query=query)
        for item in raw_items
        if isinstance(item, dict)
    ]
    total_records = _as_int(payload.get("total"), default=_as_int(payload.get("totalRegistros")))
    total_pages = _as_int(payload.get("totalPaginas"))
    if total_pages <= 0 and page_size > 0 and total_records > 0:
        total_pages = max(1, (total_records + page_size - 1) // page_size)
    elif total_pages <= 0:
        total_pages = 1 if items else 0
    remaining = max(0, total_pages - page) if total_pages else 0
    return BiddingPage(
        items=items,
        page=page,
        page_size=page_size,
        total_records=total_records,
        total_pages=total_pages,
        remaining_pages=remaining,
        empty=not items,
    )


def parse_search_notice(item: dict, *, query: str = "") -> BiddingNotice:
    """Converte um hit da API de busca do portal em BiddingNotice."""
    object_text = str(
        item.get("description")
        or item.get("objetoCompra")
        or item.get("title")
        or ""
    ).strip()
    complementary = str(item.get("informacao_complementar") or item.get("informacaoComplementar") or "").strip()
    open_raw = (
        item.get("data_inicio_recebimento_propostas")
        or item.get("data_inicio_vigencia")
        or item.get("dataAberturaProposta")
    )
    close_raw = (
        item.get("data_fim_recebimento_propostas")
        or item.get("data_fim_vigencia")
        or item.get("dataEncerramentoProposta")
    )
    source_url = str(item.get("link_sistema_origem") or item.get("linkSistemaOrigem") or "").strip()
    if not source_url:
        item_url = str(item.get("item_url") or "").strip()
        if item_url.startswith("http"):
            source_url = item_url
        elif item_url.startswith("/"):
            source_url = f"https://pncp.gov.br{item_url}"
    matched = (query.strip(),) if query.strip() else ()
    return BiddingNotice(
        control_number=str(
            item.get("numero_controle_pncp") or item.get("numeroControlePNCP") or ""
        ).strip(),
        object_text=object_text,
        complementary_info=complementary,
        estimated_value=_as_decimal(
            item.get("valor_total_estimado")
            if item.get("valor_total_estimado") is not None
            else item.get("valorTotalEstimado")
        ),
        proposal_open_at=_as_datetime(open_raw if open_raw else None),
        proposal_close_at=_as_datetime(close_raw if close_raw else None),
        status_name=str(item.get("situacao_nome") or item.get("situacaoCompraNome") or "").strip(),
        modality_name=str(
            item.get("modalidade_licitacao_nome") or item.get("modalidadeNome") or ""
        ).strip(),
        agency_name=str(item.get("orgao_nome") or "").strip(),
        uf=str(item.get("uf") or "").strip(),
        municipality=_municipality_from_payload(item),
        source_url=source_url,
        matched_terms=matched,
    )


def simulated_notices(*, today: date | None = None) -> list[BiddingNotice]:
    """Dados locais para desenvolvimento quando o PNCP está indisponível ou em modo sim."""
    current = today or datetime.now(BRASILIA).date()
    open_at = datetime(current.year, current.month, current.day, 8, 0, tzinfo=BRASILIA)
    close_at = open_at + timedelta(days=14)
    closed_close = open_at - timedelta(days=5)
    return [
        BiddingNotice(
            control_number="SIM-PNCP-001",
            object_text="Aquisição de notebooks e estações de trabalho para laboratórios",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("185000.00"),
            proposal_open_at=open_at - timedelta(days=3),
            proposal_close_at=close_at,
            status_name="Divulgada no PNCP",
            modality_name="Pregão Eletrônico",
            agency_name="Órgão Simulado Federal",
            uf="DF",
            source_url="https://pncp.gov.br/",
            matched_terms=("notebook",),
        ),
        BiddingNotice(
            control_number="SIM-PNCP-002",
            object_text="Fornecimento de nobreaks e equipamentos de TI",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("92000.50"),
            proposal_open_at=open_at - timedelta(days=1),
            proposal_close_at=close_at + timedelta(days=3),
            status_name="Divulgada no PNCP",
            modality_name="Pregão Eletrônico",
            agency_name="Prefeitura Simulada",
            uf="SP",
            source_url="https://pncp.gov.br/",
            matched_terms=("nobreak", "equipamentos de TI"),
        ),
        BiddingNotice(
            control_number="SIM-PNCP-003",
            object_text="Renovação de licenças de software corporativo",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("45000.00"),
            proposal_open_at=open_at - timedelta(days=20),
            proposal_close_at=closed_close,
            status_name="Encerrada",
            modality_name="Dispensa",
            agency_name="Autarquia Simulada",
            uf="RJ",
            source_url="https://pncp.gov.br/",
            matched_terms=("licença de software",),
        ),
        BiddingNotice(
            control_number="SIM-PNCP-004",
            object_text="Contrato de impressoras multifuncionais",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("31000.00"),
            proposal_open_at=open_at,
            proposal_close_at=close_at + timedelta(days=7),
            status_name="Divulgada no PNCP",
            modality_name="Pregão Eletrônico",
            agency_name="Prefeitura Municipal de Muriaé",
            uf="MG",
            municipality="Muriaé",
            source_url="https://pncp.gov.br/",
            matched_terms=("impressora",),
        ),
        BiddingNotice(
            control_number="SIM-PNCP-005",
            object_text="Aquisição de HD externo e discos rígidos para backup institucional",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("27500.00"),
            proposal_open_at=open_at - timedelta(days=2),
            proposal_close_at=close_at + timedelta(days=5),
            status_name="Divulgada no PNCP",
            modality_name="Pregão Eletrônico",
            agency_name="Secretaria Simulada de Tecnologia",
            uf="PR",
            source_url="https://pncp.gov.br/",
            matched_terms=("hd",),
        ),
        BiddingNotice(
            control_number="SIM-PNCP-006",
            object_text="Fornecimento de SSD NVMe e unidades de armazenamento sólido",
            complementary_info="Dados simulados — ambiente local Apex Holding",
            estimated_value=Decimal("68400.00"),
            proposal_open_at=open_at - timedelta(days=4),
            proposal_close_at=close_at + timedelta(days=10),
            status_name="Divulgada no PNCP",
            modality_name="Pregão Eletrônico",
            agency_name="Tribunal Simulado Regional",
            uf="BA",
            source_url="https://pncp.gov.br/",
            matched_terms=("ssd",),
        ),
    ]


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
    """Janela local (filtros / orquestrador). Independente dos params HTTP da proposta.

    `data_inicial` vazia = sem limite inferior (âncora 2000-01-01).
    `data_final` vazia = sem limite superior (`date.max`) — **não** inventa +60d.
    Para filtro opcional do dashboard (ambos vazios = sem filtro), use
    `optional_date_window` em `dashboard.py`.
    """
    end_raw = (data_final or "").strip()
    start_raw = (data_inicial or "").strip()
    end = (
        datetime.strptime(format_pncp_date(end_raw), "%Y%m%d").date()
        if end_raw
        else date.max
    )
    if start_raw:
        start = datetime.strptime(format_pncp_date(start_raw), "%Y%m%d").date()
    else:
        start = date(2000, 1, 1)
    if start > end:
        raise PncpError("dataInicial não pode ser posterior a dataFinal.")
    return start, end
