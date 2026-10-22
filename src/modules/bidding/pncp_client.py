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
MIN_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
BRASILIA = timezone(timedelta(hours=-3))

DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_CAP_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300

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
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)


class BiddingScan(BaseModel):
    """Resultado de uma varredura paginada."""

    model_config = ConfigDict(frozen=True)

    items: list[BiddingNotice]
    truncated: bool = False
    pages_read: int = 0
    source: str = "live"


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

    def get(self, params: dict[str, str | int]) -> dict | None:
        path = self._path_for(params)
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

    def put(self, params: dict[str, str | int], payload: dict) -> None:
        path = self._path_for(params)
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

    def _path_for(self, params: dict[str, str | int]) -> Path:
        digest = hashlib.sha256(
            json.dumps(params, sort_keys=True, separators=(",", ":")).encode("utf-8")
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
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_cap: float = DEFAULT_BACKOFF_CAP_SECONDS,
        cache: PncpResponseCache | None = None,
        use_cache: bool = True,
        sleeper: SleepFn | None = None,
    ) -> None:
        self._session = session or requests.Session()
        self._timeout = timeout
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
        payload, source = self._get(params)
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
        sources = {first.source}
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

    def _get(self, params: dict[str, str | int]) -> tuple[dict | None, str]:
        """GET com cache read-through, retries e backoff em HTTP 429."""
        last_retry_after: float | None = None
        attempts = self._max_retries + 1
        for attempt in range(attempts):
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
                cached = self._cached_payload(params)
                if cached is not None:
                    LOGGER.warning("pncp.connection_fallback_cache params=%s", params)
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
            self._store_cache(params, body)
            return body, "live"

        cached = self._cached_payload(params)
        if cached is not None:
            LOGGER.warning("pncp.rate_limit_fallback_cache params=%s", params)
            return cached, "cache"
        raise PncpRateLimitError(
            "PNCP limitou a taxa de consultas (HTTP 429).",
            retry_after=last_retry_after,
        )

    def _cached_payload(self, params: dict[str, str | int]) -> dict | None:
        if not self._use_cache or self._cache is None:
            return None
        return self._cache.get(params)

    def _store_cache(self, params: dict[str, str | int], payload: dict) -> None:
        if not self._use_cache or self._cache is None:
            return
        self._cache.put(params, payload)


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
            agency_name="Instituto Simulado de Pesquisa",
            uf="MG",
            source_url="https://pncp.gov.br/",
            matched_terms=("impressora",),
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
    start = datetime.strptime(format_pncp_date(data_inicial), "%Y%m%d").date()
    end = datetime.strptime(format_pncp_date(data_final), "%Y%m%d").date()
    if start > end:
        raise PncpError("dataInicial não pode ser posterior a dataFinal.")
    return start, end
