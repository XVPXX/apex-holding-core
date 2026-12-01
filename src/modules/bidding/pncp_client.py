"""Cliente da API oficial de consulta do PNCP para propostas abertas."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable

import requests
from pydantic import BaseModel, ConfigDict, Field

PROPOSTA_URL = "https://pncp.gov.br/api/consulta/v1/contratacoes/proposta"
SEARCH_URL = "https://pncp.gov.br/api/search/"
# Quando `&uf=` volta vazio, segue páginas até juntar este tanto ou bater o teto.
UF_FILL_TARGET = 8
UF_PAGE_LIMIT = 8
# Manual PNCP §11.13 — itens oficiais da contratação (lista JSON).
# Nota: `/api/pncp/v1/contratacoespublicas/{cnpj}/{ano}/{sequencial}/itens` retorna 404;
# Itens/arquivos seguem em `/api/pncp/v1/orgaos/...`; o **cadastro** da compra
# migrou para `/api/consulta/v1/orgaos/...` (a rota antiga responde HTTP 301 JSON
# sem header Location — requests não segue sozinho).
ITENS_URL_TEMPLATE = (
    "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens"
)
COMPRA_URL_TEMPLATE = (
    "https://pncp.gov.br/api/consulta/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}"
)
# Legado (301 JSON) — mantido só para detectar/migrar respostas antigas.
COMPRA_URL_LEGACY_TEMPLATE = (
    "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}"
)
ARQUIVOS_URL_TEMPLATE = (
    "https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/arquivos"
)
_MOVED_ENDPOINT_RE = re.compile(
    r"movido para:\s*(https://pncp\.gov\.br/api/[^\s\"'}]+)",
    re.IGNORECASE,
)
# Alias documentado em handoffs (não funcional no portal atual).
ITENS_URL_ALIAS_TEMPLATE = (
    "https://pncp.gov.br/api/pncp/v1/contratacoespublicas/{cnpj}/{ano}/{sequencial}/itens"
)
EDITAL_PUBLIC_URL_TEMPLATE = (
    "https://pncp.gov.br/app/editais/{cnpj}/{ano}/{sequencial}"
)
# numeroControlePNCP: {cnpj}-{modalidade}-{sequencial}/{ano}
CONTROL_NUMBER_RE = re.compile(
    r"^(?P<cnpj>\d{14})-(?P<modality>\d+)-(?P<sequencial>\d{1,6})/(?P<ano>\d{4})$"
)
# Link público: /app/editais|compras/{cnpj}/{ano}/{sequencial}
PNCP_EDITAL_PATH_RE = re.compile(
    r"/(?:app/)?(?:editais|compras)/(?P<cnpj>\d{14})/(?P<ano>\d{4})/(?P<sequencial>\d{1,6})"
    r"(?:/|$|\?|#)",
    re.IGNORECASE,
)
MIN_PAGE_SIZE = 10
# Portal `/api/search/` aceita até 100 (validado); 50 é o default live estável.
MAX_PAGE_SIZE = 100
BRASILIA = timezone(timedelta(hours=-3))

DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_BASE_SECONDS = 1.0
DEFAULT_BACKOFF_CAP_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300
# Timeout por request HTTP — páginas grandes (`tam_pagina=50/100`) precisam
# de folga; falha → soft-fallback SQLite / cache HTTP.
DEFAULT_HTTP_TIMEOUT = 8.0
DEFAULT_SEARCH_STATUS = "recebendo_proposta"
DEFAULT_SEARCH_DOC_TYPE = "edital"
# Varredura profunda na busca nativa do portal (`?q=`): sync worker / batch.
DEEP_QUERY_MAX_PAGES = 5
# Radar live: páginas 1..N em paralelo no `/api/search/` (fidelidade vs site).
LIVE_SEARCH_PAGE_SIZE = 50
LIVE_SEARCH_MAX_PAGES = 3
# UF-only / browse em `/contratacoes/proposta` (sync worker): até 10 páginas.
PROPOSTA_MAX_PAGES = 10
# Radar interativo sem termo: 1 página em /proposta (filtros nativos).
LIVE_PROPOSTA_MAX_PAGES = 1
# Orçamento total de wall-clock para varredura live do Radar (portal paralelo).
LIVE_SCAN_BUDGET_SECONDS = 20.0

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


class ControlNumberParts(BaseModel):
    """Partes do número de controle PNCP (`cnpj-modalidade-sequencial/ano`)."""

    model_config = ConfigDict(frozen=True)

    cnpj: str
    ano: int
    sequencial: int
    modality: int | None = None


class PncpLotItem(BaseModel):
    """Item oficial da contratação (API de itens PNCP)."""

    model_config = ConfigDict(frozen=True)

    item_number: int
    description: str
    quantity: Decimal
    unit_measure: str = ""
    unit_estimate: Decimal | None = None
    line_total: Decimal | None = None
    material_or_service: str = ""
    complementary_info: str = ""
    short_label: str = ""
    budget_secret: bool = False
    quantity_uncertain: bool = False
    quantity_note: str = ""


class PncpAttachment(BaseModel):
    """Anexo / documento da contratação (PDF, termo de referência, …)."""

    model_config = ConfigDict(frozen=True)

    title: str = ""
    url: str = ""
    document_type: str = ""
    sequence: int | None = None


class BiddingNotice(BaseModel):
    """Contratação normalizada a partir do retorno do PNCP."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    object_text: str = ""
    complementary_info: str = ""
    estimated_value: Decimal | None = None
    budget_secret: bool = False
    proposal_open_at: datetime | None = None
    proposal_close_at: datetime | None = None
    status_name: str = ""
    modality_name: str = ""
    agency_name: str = ""
    uf: str = ""
    municipality: str = ""
    source_url: str = ""
    matched_terms: tuple[str, ...] = Field(default_factory=tuple)


def _uf_scan_note(uf: str | None, found: int, pages_read: int, stopped: bool) -> str:
    wanted = normalize_uf(uf) if (uf or "").strip() else ""
    if not wanted:
        return ""
    if found:
        return f"{found} edital(is) em {wanted} após {pages_read} página(s) do PNCP."
    if stopped:
        return (
            f"A consulta ao PNCP parou na página {pages_read} antes de achar editais em {wanted}."
        )
    return f"Nada encontrado em {wanted} nas {pages_read} páginas consultadas do PNCP."


class BiddingScan(BaseModel):
    """Resultado de uma varredura paginada."""

    model_config = ConfigDict(frozen=True)

    items: list[BiddingNotice]
    truncated: bool = False
    pages_read: int = 0
    source: str = "live"
    total_records: int = 0
    note: str = ""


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


def _relocated_endpoint_url(response: object, current_url: str) -> str | None:
    """Extrai a nova URL de um 301 JSON do PNCP (sem header Location)."""
    headers = getattr(response, "headers", None) or {}
    location = ""
    if hasattr(headers, "get"):
        location = str(headers.get("Location") or headers.get("location") or "").strip()
    if location:
        if location.startswith("/"):
            return f"https://pncp.gov.br{location}"
        return location
    body: dict | list | None = None
    try:
        raw_json = getattr(response, "json", None)
        if callable(raw_json):
            parsed = raw_json()
            if isinstance(parsed, dict):
                body = parsed
    except Exception:
        body = None
    message = ""
    if isinstance(body, dict):
        message = str(body.get("message") or body.get("error") or "")
    if not message:
        text = getattr(response, "text", None)
        if isinstance(text, str):
            message = text
        else:
            content = getattr(response, "content", b"") or b""
            if isinstance(content, (bytes, bytearray)):
                message = bytes(content).decode("utf-8", errors="ignore")
    match = _MOVED_ENDPOINT_RE.search(message or "")
    if not match:
        # Atalho conhecido: /api/pncp/v1/orgaos/.../compras → /api/consulta/v1/...
        legacy = "/api/pncp/v1/orgaos/"
        if legacy in current_url and "/compras/" in current_url:
            return current_url.replace(legacy, "/api/consulta/v1/orgaos/", 1)
        return None
    return match.group(1).rstrip(".,;)")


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


def _payload_item_count(body: dict | list) -> int:
    """Contagem diagnóstica de itens no JSON do PNCP (dict.data ou list)."""
    if isinstance(body, list):
        return len(body)
    if isinstance(body, dict):
        data = body.get("data")
        if isinstance(data, list):
            return len(data)
        items = body.get("items")
        if isinstance(items, list):
            return len(items)
    return 0


def _payload_total_records(body: dict | list) -> int | None:
    """Total declarado pelo PNCP (`total` / `totalRegistros`), se presente."""
    if not isinstance(body, dict):
        return None
    for key in ("total", "totalRegistros", "total_registros"):
        raw = body.get(key)
        if raw is None or raw == "":
            continue
        try:
            return int(raw)
        except (TypeError, ValueError):
            continue
    return None


def format_pncp_request_url(url: str, params: dict[str, str | int] | None) -> str:
    """URL completa com query string (log de comparabilidade vs site PNCP)."""
    from urllib.parse import urlencode

    if not params:
        return url
    # Ordenação estável para diff fácil nos logs.
    pairs = sorted((str(k), str(v)) for k, v in params.items())
    return f"{url}?{urlencode(pairs)}"


def _pncp_money_param(value: float | int | str) -> str:
    """Serializa capital para query param PNCP (ponto decimal, sem milhar)."""
    text = str(value).strip().replace(" ", "").replace(",", ".")
    try:
        return f"{float(text):.2f}"
    except ValueError:
        return text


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
    """Normaliza termo de busca nativa para o PNCP.

    Strip, colapsa espaços, remove acentuação e faz casefold
    (ex.: ``"Memória"`` → ``"memoria"``). A API pública indexa sem acento;
    enviar acentuado omite a maioria dos editais.
    """
    import unicodedata

    collapsed = " ".join((q or "").strip().split())
    if not collapsed:
        return ""
    decomposed = unicodedata.normalize("NFKD", collapsed)
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return without_marks.casefold()


def parse_control_number(control_number: str) -> ControlNumberParts | None:
    """Extrai CNPJ / ano / sequencial de ``16695025000197-1-001135/2026``."""
    text = (control_number or "").strip()
    match = CONTROL_NUMBER_RE.match(text)
    if not match:
        return None
    try:
        sequencial = int(match.group("sequencial"))
        ano = int(match.group("ano"))
        modality = int(match.group("modality"))
    except ValueError:
        return None
    if sequencial <= 0 or ano < 2000:
        return None
    return ControlNumberParts(
        cnpj=match.group("cnpj"),
        ano=ano,
        sequencial=sequencial,
        modality=modality,
    )


def parse_pncp_reference(raw: str) -> ControlNumberParts | None:
    """Aceita ID de controle PNCP ou URL pública ``/app/editais/{cnpj}/{ano}/{seq}``.

    URLs sem modalidade devolvem ``modality=None`` — a API de compra completa o
    ``numeroControlePNCP`` depois.
    """
    text = (raw or "").strip()
    if not text:
        return None
    # Cole às vezes cola o ID no final de uma frase ou com espaços.
    compact = re.sub(r"\s+", "", text)
    parts = parse_control_number(compact)
    if parts is not None:
        return parts
    # ID solto no meio do texto (ex.: "ver 0016…-1-000005/2026 no portal").
    embedded = CONTROL_NUMBER_RE.search(compact)
    if embedded:
        return parse_control_number(embedded.group(0))
    path_match = PNCP_EDITAL_PATH_RE.search(text)
    if path_match is None:
        path_match = PNCP_EDITAL_PATH_RE.search(compact)
    if path_match is None:
        return None
    try:
        sequencial = int(path_match.group("sequencial"))
        ano = int(path_match.group("ano"))
    except ValueError:
        return None
    if sequencial <= 0 or ano < 2000:
        return None
    return ControlNumberParts(
        cnpj=path_match.group("cnpj"),
        ano=ano,
        sequencial=sequencial,
        modality=None,
    )


def match_notice_to_parts(
    notices: list[BiddingNotice],
    parts: ControlNumberParts,
) -> BiddingNotice | None:
    """Escolhe o edital cujo controle/URL casa com CNPJ + ano + sequencial."""
    target_control = None
    if parts.modality is not None:
        target_control = (
            f"{parts.cnpj}-{parts.modality}-"
            f"{parts.sequencial:06d}/{parts.ano}"
        )
    needle_path = f"/{parts.cnpj}/{parts.ano}/{parts.sequencial}"
    for notice in notices:
        control = (notice.control_number or "").strip()
        if target_control and control == target_control:
            return notice
        parsed = parse_control_number(control)
        if parsed is not None:
            if (
                parsed.cnpj == parts.cnpj
                and parsed.ano == parts.ano
                and parsed.sequencial == parts.sequencial
            ):
                return notice
        hay = f"{control} {notice.source_url or ''}"
        if needle_path in hay.replace(" ", ""):
            return notice
    return None


def compra_api_url(cnpj: str, ano: int, sequencial: int) -> str:
    """URL da contratação (cadastro + órgão + valores)."""
    return COMPRA_URL_TEMPLATE.format(
        cnpj=str(cnpj).strip(),
        ano=int(ano),
        sequencial=int(sequencial),
    )


def arquivos_api_url(cnpj: str, ano: int, sequencial: int) -> str:
    """URL da lista de anexos (PDF / termo de referência)."""
    return ARQUIVOS_URL_TEMPLATE.format(
        cnpj=str(cnpj).strip(),
        ano=int(ano),
        sequencial=int(sequencial),
    )


def edital_public_url(
    cnpj: str,
    ano: int,
    sequencial: int,
) -> str:
    """URL pública do edital: ``/app/editais/{cnpj}/{ano}/{sequencial}``."""
    return EDITAL_PUBLIC_URL_TEMPLATE.format(
        cnpj=str(cnpj).strip(),
        ano=int(ano),
        sequencial=int(sequencial),
    )


def edital_public_url_for_control(control_number: str) -> str:
    """Resolve o link «Abrir no PNCP» a partir do número de controle."""
    parts = parse_control_number(control_number)
    if parts is None:
        return ""
    return edital_public_url(parts.cnpj, parts.ano, parts.sequencial)


def itens_api_url(cnpj: str, ano: int, sequencial: int) -> str:
    """URL oficial dos itens da contratação (Manual PNCP §11.13)."""
    return ITENS_URL_TEMPLATE.format(
        cnpj=str(cnpj).strip(),
        ano=int(ano),
        sequencial=int(sequencial),
    )


def short_item_label(description: str) -> str:
    """Rótulo curto para painel (Bolsa, Câmera, Cartão 128GB, …)."""
    text = re.sub(r"\s+", " ", (description or "").strip())
    if not text:
        return ""
    upper = text.upper()
    # Ordem: mais específico primeiro (leitor antes de cartão).
    if "LEITOR DE CARTAO" in upper or "LEITOR DE CARTÃO" in upper:
        return "Leitor"
    if "CARTAO DE MEMORIA" in upper or "CARTÃO DE MEMÓRIA" in upper:
        cap = re.search(r"(\d+)\s*GB", text, re.IGNORECASE)
        return f"Cartão {cap.group(1)}GB" if cap else "Cartão de Memória"
    if "LENTE OBJETIVA" in upper or upper.startswith("LENTE "):
        focal = re.search(r"(\d+)\s*MM", text, re.IGNORECASE)
        return f"Lente {focal.group(1)}mm" if focal else "Lente"
    if "MICROFONE" in upper:
        return "Microfone"
    if "BATERIA" in upper:
        return "Bateria"
    if "CAMERA" in upper or "CÂMERA" in upper:
        return "Câmera"
    if "BOLSA" in upper:
        return "Bolsa"
    # Fallback: trecho antes do primeiro separador técnico.
    head = re.split(r"\s*[-–;:]\s*", text, maxsplit=1)[0].strip()
    return head[:48] if head else text[:48]


# Quantidade 1 com unitário neste patamar costuma ser o total do item
# gravado no campo de preço unitário (o caso dos computadores de Muriaé).
_HUGE_SINGLE_UNIT = Decimal("50000")


def assess_item_quantity(
    quantity: Decimal,
    unit_estimate: Decimal | None,
    line_total: Decimal | None,
) -> tuple[bool, str]:
    """Marca quantidade duvidosa antes de calcular margem.

    O PNCP manda ``quantidade``, ``valorUnitarioEstimado`` e ``valorTotal``.
    Quando a quantidade vem 1 e o unitário é o valor do lote, a margem
    compara o custo de uma unidade com o total do item.
    """
    notes: list[str] = []
    qty = quantity if quantity is not None else Decimal("0")
    if qty <= 0:
        notes.append("o PNCP não informou a quantidade")
    if (
        unit_estimate is not None
        and line_total is not None
        and qty > 0
        and line_total > 0
    ):
        expected = (unit_estimate * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        gap = abs(expected - line_total)
        if gap > Decimal("0.05") and gap / line_total > Decimal("0.02"):
            notes.append("preço unitário × quantidade não fecha com o total do item")
    if qty <= 1 and unit_estimate is not None and unit_estimate >= _HUGE_SINGLE_UNIT:
        notes.append("quantidade 1 com valor unitário muito alto — confira se não é o total")
    return bool(notes), " ".join(notes)


def parse_lot_item(raw: dict) -> PncpLotItem:
    """Normaliza um item da API oficial de itens."""
    description = str(raw.get("descricao") or "").strip()
    qty = _as_decimal(raw.get("quantidade")) or Decimal("0")
    unit_est, unit_secret = parse_estimated_money(
        raw.get("valorUnitarioEstimado"),
        secret_flag=raw.get("orcamentoSigiloso"),
    )
    line_total, line_secret = parse_estimated_money(
        raw.get("valorTotal"),
        secret_flag=raw.get("orcamentoSigiloso"),
    )
    budget_secret = unit_secret or line_secret or _truthy_flag(raw.get("orcamentoSigiloso"))
    if line_total is None and unit_est is not None and qty > 0 and not budget_secret:
        line_total = (unit_est * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if unit_est is not None:
        unit_est = unit_est.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if line_total is not None:
        line_total = line_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    uncertain, quantity_note = (False, "")
    if not budget_secret:
        uncertain, quantity_note = assess_item_quantity(qty, unit_est, line_total)
    return PncpLotItem(
        item_number=_as_int(raw.get("numeroItem"), default=0),
        description=description,
        quantity=qty,
        unit_measure=str(raw.get("unidadeMedida") or "").strip(),
        unit_estimate=unit_est,
        line_total=line_total,
        material_or_service=str(
            raw.get("materialOuServicoNome") or raw.get("materialOuServico") or ""
        ).strip(),
        complementary_info=str(raw.get("informacaoComplementar") or "").strip(),
        short_label=short_item_label(description),
        budget_secret=budget_secret,
        quantity_uncertain=uncertain,
        quantity_note=quantity_note,
    )


def parse_lot_items(payload: object) -> list[PncpLotItem]:
    """Aceita lista pura ou envelope ``{data|itens: [...]}`` da API de itens."""
    raw_items: list = []
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        candidate = payload.get("itens")
        if candidate is None:
            candidate = payload.get("data")
        if candidate is None:
            candidate = payload.get("items")
        if isinstance(candidate, list):
            raw_items = candidate
    items = [
        parse_lot_item(item)
        for item in raw_items
        if isinstance(item, dict) and str(item.get("descricao") or "").strip()
    ]
    items.sort(key=lambda row: row.item_number)
    return items


def parse_compra_notice(
    item: dict,
    *,
    parts: ControlNumberParts | None = None,
) -> BiddingNotice:
    """Normaliza o JSON de ``/orgaos/.../compras/{ano}/{sequencial}``."""
    notice = parse_notice(item)
    control = notice.control_number
    if not control and parts is not None:
        modality = parts.modality if parts.modality is not None else 1
        control = (
            f"{parts.cnpj}-{modality}-"
            f"{parts.sequencial:06d}/{parts.ano}"
        )
    source_url = notice.source_url
    if not source_url and parts is not None:
        source_url = edital_public_url(parts.cnpj, parts.ano, parts.sequencial)
    elif not source_url and control:
        source_url = edital_public_url_for_control(control)
    if control != notice.control_number or source_url != notice.source_url:
        return notice.model_copy(
            update={"control_number": control, "source_url": source_url}
        )
    return notice


def parse_attachments(
    payload: object,
    *,
    cnpj: str,
    ano: int,
    sequencial: int,
) -> list[PncpAttachment]:
    """Normaliza a lista de arquivos oficiais da contratação."""
    raw_items: list = []
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        for key in ("data", "arquivos", "items", "documentos"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                raw_items = candidate
                break
    attachments: list[PncpAttachment] = []
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            continue
        title = str(
            raw.get("titulo")
            or raw.get("nome")
            or raw.get("tituloDocumento")
            or raw.get("tipoDocumentoNome")
            or f"Anexo {index + 1}"
        ).strip()
        seq = _as_int(raw.get("sequencialDocumento"), default=index + 1)
        href = str(
            raw.get("url")
            or raw.get("uri")
            or raw.get("link")
            or raw.get("urlDocumento")
            or ""
        ).strip()
        if not href:
            href = (
                f"https://pncp.gov.br/api/pncp/v1/orgaos/{cnpj}/compras/"
                f"{ano}/{sequencial}/arquivos/{seq}"
            )
        elif href.startswith("/"):
            href = f"https://pncp.gov.br{href}"
        doc_type = str(
            raw.get("tipoDocumentoNome")
            or raw.get("tipoDocumentoDescricao")
            or raw.get("tipo")
            or ""
        ).strip()
        attachments.append(
            PncpAttachment(
                title=title or f"Anexo {seq}",
                url=href,
                document_type=doc_type,
                sequence=seq if seq > 0 else None,
            )
        )
    return attachments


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
        codigo_municipio_ibge: int | None = None,
        valor_minimo: float | int | str | None = None,
        valor_maximo: float | int | str | None = None,
        data_inicial: str | None = None,
        registro_preco: bool | None = None,
    ) -> BiddingPage:
        """Busca uma página em `/v1/contratacoes/proposta`.

        Params nativos: `dataFinal`, `dataInicial` (opcional), `uf`,
        `codigoModalidadeContratacao`, `codigoMunicipioIbge`, `valorMinimo`/
        `valorMaximo`, `registroPreco`. `q` textual **não** existe nesta rota
        (vai para `/api/search/`).
        """
        params = self._proposta_params(
            data_final,
            q=q,
            uf=uf,
            pagina=pagina,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
            codigo_municipio_ibge=codigo_municipio_ibge,
            valor_minimo=valor_minimo,
            valor_maximo=valor_maximo,
            data_inicial=data_inicial,
            registro_preco=registro_preco,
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
        codigo_municipio_ibge: int | None = None,
        valor_minimo: float | int | str | None = None,
        valor_maximo: float | int | str | None = None,
        data_inicial: str | None = None,
        registro_preco: bool | None = None,
        max_pages: int | None = None,
    ) -> BiddingScan:
        """Percorre páginas de `/contratacoes/proposta` com filtros nativos.

        Cap padrão: `self._max_pages` (default `PROPOSTA_MAX_PAGES`=10).
        `q` textual não existe nesta rota — use `/api/search/`.
        """
        _ = q  # `q` não existe no OpenAPI de /proposta — busca textual via /api/search/
        page_cap = self._max_pages if max_pages is None else max(1, int(max_pages))
        # Radar live (cap ≤ LIVE): orçamento curto; sync worker (cap alto): sem budget.
        walk_budget = (
            LIVE_SCAN_BUDGET_SECONDS
            if page_cap <= LIVE_PROPOSTA_MAX_PAGES
            else None
        )
        first = self.consultar_propostas(
            data_final,
            uf=uf,
            pagina=1,
            tamanho_pagina=tamanho_pagina,
            codigo_modalidade=codigo_modalidade,
            codigo_municipio_ibge=codigo_municipio_ibge,
            valor_minimo=valor_minimo,
            valor_maximo=valor_maximo,
            data_inicial=data_inicial,
            registro_preco=registro_preco,
        )
        return self._walk_pages(
            first,
            fetch_page=lambda pagina: self.consultar_propostas(
                data_final,
                uf=uf,
                pagina=pagina,
                tamanho_pagina=tamanho_pagina,
                codigo_modalidade=codigo_modalidade,
                codigo_municipio_ibge=codigo_municipio_ibge,
                valor_minimo=valor_minimo,
                valor_maximo=valor_maximo,
                data_inicial=data_inicial,
                registro_preco=registro_preco,
            ),
            max_pages=page_cap,
            budget_seconds=walk_budget,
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
        # A API pública às vezes ignora `&uf=`. O contrato do cliente é filtrar.
        wanted_uf = normalize_uf(uf) if (uf or "").strip() else ""
        if wanted_uf:
            kept = [item for item in page.items if (item.uf or "").strip().upper() == wanted_uf]
            page = page.model_copy(update={"items": kept, "empty": not kept})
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
        parallel: bool = False,
    ) -> BiddingScan:
        """Percorre páginas da busca nativa `q` e/ou `uf`.

        Com ``parallel=True`` (Radar live): fetch concorrente das páginas
        ``1..max_pages`` (default ``LIVE_SEARCH_MAX_PAGES``).
        """
        page_cap = (
            LIVE_SEARCH_MAX_PAGES
            if max_pages is None and parallel
            else (DEEP_QUERY_MAX_PAGES if max_pages is None else max(1, int(max_pages)))
        )
        page_size = (
            max(MIN_PAGE_SIZE, min(int(tamanho_pagina or LIVE_SEARCH_PAGE_SIZE), MAX_PAGE_SIZE))
            if parallel
            else tamanho_pagina
        )
        if parallel and page_cap > 1:
            return self._buscar_paginas_paralelas(
                q,
                tamanho_pagina=page_size,
                status=status,
                tipos_documento=tipos_documento,
                data_inicio=data_inicio,
                data_fim=data_fim,
                uf=uf,
                max_pages=page_cap,
                somente_ativas=somente_ativas,
                today=today,
            )
        first = self.buscar(
            q,
            pagina=1,
            tamanho_pagina=page_size,
            status=status,
            tipos_documento=tipos_documento,
            data_inicio=data_inicio,
            data_fim=data_fim,
            uf=uf,
            somente_ativas=somente_ativas,
            today=today,
        )
        scan = self._walk_pages(
            first,
            fetch_page=lambda pagina: self.buscar(
                q,
                pagina=pagina,
                tamanho_pagina=page_size,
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
        seen = {item.control_number for item in scan.items}
        items, pages_read, stopped = self._top_up_uf_matches(
            list(scan.items),
            seen,
            pages_read=scan.pages_read,
            total_pages=int(first.total_pages or 0),
            uf=uf,
            fetch=lambda pagina: self.buscar(
                q,
                pagina=pagina,
                tamanho_pagina=page_size,
                status=status,
                tipos_documento=tipos_documento,
                data_inicio=data_inicio,
                data_fim=data_fim,
                uf=uf,
                somente_ativas=somente_ativas,
                today=today,
            ),
        )
        return scan.model_copy(
            update={
                "items": items,
                "pages_read": pages_read,
                "truncated": bool(first.total_pages and first.total_pages > pages_read),
                "note": _uf_scan_note(uf, len(items), pages_read, stopped),
            }
        )

    def _buscar_paginas_paralelas(
        self,
        q: str,
        *,
        tamanho_pagina: int,
        status: str,
        tipos_documento: str,
        data_inicio: str | None,
        data_fim: str | None,
        uf: str | None,
        max_pages: int,
        somente_ativas: bool,
        today: date | None,
    ) -> BiddingScan:
        """Fetch paralelo das páginas 1..N do `/api/search/`."""
        from concurrent.futures import ThreadPoolExecutor, as_completed

        page_cap = max(1, int(max_pages))
        pages_wanted = list(range(1, page_cap + 1))

        def _fetch(pagina: int) -> BiddingPage:
            return self.buscar(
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
            )

        by_page: dict[int, BiddingPage] = {}
        errors: list[BaseException] = []
        with ThreadPoolExecutor(max_workers=min(4, len(pages_wanted))) as pool:
            futures = {pool.submit(_fetch, p): p for p in pages_wanted}
            for fut in as_completed(futures):
                pagina = futures[fut]
                try:
                    by_page[pagina] = fut.result()
                except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
                    errors.append(exc)
                    LOGGER.warning(
                        "pncp.parallel_page_failed q=%s pagina=%s error=%s",
                        sanitize_search_term(q)[:80],
                        pagina,
                        exc,
                    )

        if not by_page:
            if errors:
                raise errors[0]
            return BiddingScan(items=[], pages_read=0, source="live", total_records=0)

        # Se página 1 revelar menos páginas totais, descarta extras vazias.
        first = by_page.get(1) or next(iter(by_page.values()))
        total_pages = int(first.total_pages or 0) or page_cap
        keep_upto = min(page_cap, total_pages) if total_pages > 0 else page_cap

        merged: list[BiddingNotice] = []
        seen: set[str] = set()
        sources: set[str] = set()
        pages_read = 0
        for pagina in range(1, keep_upto + 1):
            page = by_page.get(pagina)
            if page is None:
                continue
            pages_read += 1
            sources.add(page.source)
            for notice in page.items:
                if notice.control_number in seen:
                    continue
                seen.add(notice.control_number)
                merged.append(notice)

        source = (
            "cache"
            if sources == {"cache"}
            else ("mixed" if len(sources) > 1 else next(iter(sources), "live"))
        )
        merged, pages_read, stopped = self._top_up_uf_matches(
            merged,
            seen,
            pages_read=pages_read,
            total_pages=int(first.total_pages or 0),
            uf=uf,
            fetch=lambda pagina: self.buscar(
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
        )
        note = _uf_scan_note(uf, len(merged), pages_read, stopped)
        LOGGER.info(
            "pncp.parallel_search q=%s uf=%s pages=%s/%s raw_items=%s total=%s",
            sanitize_search_term(q)[:80],
            (uf or "").upper(),
            pages_read,
            keep_upto,
            len(merged),
            first.total_records,
        )
        return BiddingScan(
            items=merged,
            truncated=bool(first.total_pages and first.total_pages > pages_read),
            pages_read=max(1, pages_read),
            source=source,
            total_records=first.total_records or len(merged),
            note=note,
        )

    def _top_up_uf_matches(
        self,
        items: list[BiddingNotice],
        seen: set[str],
        *,
        pages_read: int,
        total_pages: int,
        uf: str | None,
        fetch: Callable[[int], BiddingPage],
    ) -> tuple[list[BiddingNotice], int, bool]:
        """Se o filtro de UF esvazia as primeiras páginas, segue até um teto."""
        wanted = normalize_uf(uf) if (uf or "").strip() else ""

        def _in_uf(rows: list[BiddingNotice]) -> int:
            if not wanted:
                return len(rows)
            return sum(1 for row in rows if (row.uf or "").strip().upper() == wanted)

        # Só estende além das páginas já pedidas quando o filtro de UF zerou o lote.
        if not wanted or _in_uf(items) > 0:
            return items, pages_read, False
        limit = min(UF_PAGE_LIMIT, total_pages or UF_PAGE_LIMIT)
        stopped = False
        pagina = pages_read + 1
        while _in_uf(items) < UF_FILL_TARGET and pagina <= limit:
            try:
                page = fetch(pagina)
            except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
                LOGGER.warning(
                    "pncp.uf_top_up_stop uf=%s pagina=%s error=%s",
                    wanted,
                    pagina,
                    exc,
                )
                stopped = True
                break
            pages_read += 1
            for notice in page.items:
                key = notice.control_number
                if key in seen:
                    continue
                seen.add(key)
                items.append(notice)
            pagina += 1
        return items, pages_read, stopped

    def consultar_itens(
        self,
        control_number: str = "",
        *,
        cnpj: str | None = None,
        ano: int | None = None,
        sequencial: int | None = None,
    ) -> list[PncpLotItem]:
        """Lista **todos** os itens oficiais da contratação.

        Endpoint vivo (Manual §11.13)::

            GET /api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens

        Aceita ``control_number`` (ex. ``16695025000197-1-001135/2026``) ou
        ``cnpj`` + ``ano`` + ``sequencial`` explícitos.
        """
        parts = None
        if (control_number or "").strip():
            parts = parse_control_number(control_number)
            if parts is None:
                raise PncpError(
                    f"Número de controle PNCP inválido: {control_number!r}."
                )
        if parts is not None:
            cnpj = parts.cnpj
            ano = parts.ano
            sequencial = parts.sequencial
        if not cnpj or ano is None or sequencial is None:
            raise PncpError(
                "Informe control_number ou cnpj + ano + sequencial para itens."
            )
        url = itens_api_url(str(cnpj), int(ano), int(sequencial))
        # Itens: resposta é lista JSON (sem query params obrigatórios).
        payload, _source = self._get_json(url, {})
        if payload is None:
            return []
        return parse_lot_items(payload)

    def consultar_compra(
        self,
        control_number: str = "",
        *,
        cnpj: str | None = None,
        ano: int | None = None,
        sequencial: int | None = None,
    ) -> BiddingNotice:
        """Cadastro oficial da contratação (órgão, valores, datas, objeto).

        Endpoint::

            GET /api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{sequencial}
        """
        parts = self._resolve_compra_parts(
            control_number, cnpj=cnpj, ano=ano, sequencial=sequencial
        )
        url = compra_api_url(parts.cnpj, parts.ano, parts.sequencial)
        payload, _source = self._get_json(url, {})
        if not isinstance(payload, dict) or not payload:
            raise PncpError(
                f"Contratação não encontrada no PNCP: "
                f"{parts.cnpj}/{parts.ano}/{parts.sequencial}."
            )
        notice = parse_compra_notice(payload, parts=parts)
        if not notice.control_number:
            raise PncpError(
                "PNCP devolveu a contratação sem numeroControlePNCP."
            )
        return notice

    def resolver_contratacao(
        self,
        control_number: str = "",
        *,
        cnpj: str | None = None,
        ano: int | None = None,
        sequencial: int | None = None,
    ) -> BiddingNotice:
        """Resolve um edital por ID/link com fallback resiliente.

        1. API de compra ``/orgaos/.../compras/{ano}/{seq}`` (cadastro completo)
        2. Busca portal ``/api/search/?q=...`` (mais estável; ignora filtro de
           status/ativas — o Copiloto analisa o edital mesmo se já encerrado)
        """
        parts = self._resolve_compra_parts(
            control_number, cnpj=cnpj, ano=ano, sequencial=sequencial
        )
        compra_error: Exception | None = None
        # A API /compras costuma travar (30s+); falha rápida → search.
        previous_timeout = self._timeout
        self._timeout = min(float(previous_timeout), 12.0)
        try:
            return self.consultar_compra(
                cnpj=parts.cnpj,
                ano=parts.ano,
                sequencial=parts.sequencial,
            )
        except (PncpConnectionError, PncpRateLimitError, PncpError) as exc:
            compra_error = exc
            LOGGER.warning(
                "pncp.compra_resolver_fallback cnpj=%s ano=%s seq=%s error=%s",
                parts.cnpj,
                parts.ano,
                parts.sequencial,
                exc,
            )
        finally:
            self._timeout = previous_timeout

        notice = self._buscar_contratacao_por_partes(parts)
        if notice is not None:
            return notice
        detail = f"{parts.cnpj}/{parts.ano}/{parts.sequencial}"
        if compra_error is not None:
            raise PncpError(
                f"Edital não encontrado no PNCP ({detail}). "
                f"Falha na API de compra: {compra_error}"
            )
        raise PncpError(f"Edital não encontrado no PNCP ({detail}).")

    def _buscar_contratacao_por_partes(
        self, parts: ControlNumberParts
    ) -> BiddingNotice | None:
        """Localiza o edital via `/api/search` por controle ou CNPJ+sequencial."""
        modality = parts.modality if parts.modality is not None else 1
        control = (
            f"{parts.cnpj}-{modality}-"
            f"{parts.sequencial:06d}/{parts.ano}"
        )
        queries = [
            control,
            f"{parts.cnpj}-{modality}-{parts.sequencial}/{parts.ano}",
            f"{parts.cnpj}/{parts.ano}/{parts.sequencial}",
            parts.cnpj,
        ]
        # Dedup preservando ordem
        seen: set[str] = set()
        ordered: list[str] = []
        for q in queries:
            key = q.casefold()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(q)

        for query in ordered:
            for with_status in (False, True):
                try:
                    page = self._search_raw_page(
                        query,
                        pagina=1,
                        tamanho_pagina=MAX_PAGE_SIZE,
                        include_status=with_status,
                    )
                except (PncpConnectionError, PncpRateLimitError, PncpError) as exc:
                    LOGGER.info(
                        "pncp.search_resolver_skip q=%s status=%s error=%s",
                        query,
                        with_status,
                        exc,
                    )
                    continue
                matched = match_notice_to_parts(page.items, parts)
                if matched is not None:
                    return matched
        return None

    def _search_raw_page(
        self,
        q: str,
        *,
        pagina: int = 1,
        tamanho_pagina: int = MAX_PAGE_SIZE,
        include_status: bool = False,
    ) -> BiddingPage:
        """Busca portal sem filtrar ativas; status opcional (Copiloto)."""
        query = sanitize_search_term(q)
        if not query:
            raise PncpError("Informe q (termo) para a busca nativa do PNCP.")
        self._validate_pagination(pagina, tamanho_pagina)
        params: dict[str, str | int] = {
            "q": query,
            "pagina": pagina,
            "tam_pagina": tamanho_pagina,
            "tipos_documento": DEFAULT_SEARCH_DOC_TYPE,
            "ordenacao": "-data",
        }
        if include_status:
            params["status"] = DEFAULT_SEARCH_STATUS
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
            query=query,
        )
        return page.model_copy(update={"source": source})

    def consultar_arquivos(
        self,
        control_number: str = "",
        *,
        cnpj: str | None = None,
        ano: int | None = None,
        sequencial: int | None = None,
    ) -> list[PncpAttachment]:
        """Anexos oficiais (edital PDF, termo de referência, etc.)."""
        parts = self._resolve_compra_parts(
            control_number, cnpj=cnpj, ano=ano, sequencial=sequencial
        )
        url = arquivos_api_url(parts.cnpj, parts.ano, parts.sequencial)
        try:
            payload, _source = self._get_json(url, {})
        except PncpError:
            return []
        return parse_attachments(
            payload,
            cnpj=parts.cnpj,
            ano=parts.ano,
            sequencial=parts.sequencial,
        )

    def _resolve_compra_parts(
        self,
        control_number: str = "",
        *,
        cnpj: str | None = None,
        ano: int | None = None,
        sequencial: int | None = None,
    ) -> ControlNumberParts:
        text = (control_number or "").strip()
        if text:
            parts = parse_pncp_reference(text) or parse_control_number(text)
            if parts is None:
                raise PncpError(
                    f"Número de controle ou link PNCP inválido: {control_number!r}."
                )
            return parts
        if not cnpj or ano is None or sequencial is None:
            raise PncpError(
                "Informe control_number/link ou cnpj + ano + sequencial."
            )
        return ControlNumberParts(
            cnpj=str(cnpj).strip(),
            ano=int(ano),
            sequencial=int(sequencial),
            modality=None,
        )

    def _walk_pages(
        self,
        first: BiddingPage,
        *,
        fetch_page: Callable[[int], BiddingPage],
        max_pages: int | None = None,
        budget_seconds: float | None = None,
    ) -> BiddingScan:
        page_cap = self._max_pages if max_pages is None else max(1, int(max_pages))
        items = list(first.items)
        pages_read = 1
        sources = {first.source}
        last_page = min(first.total_pages, page_cap) if first.total_pages else 1
        started = time.monotonic()
        for pagina in range(2, last_page + 1):
            if budget_seconds is not None and (time.monotonic() - started) >= float(
                budget_seconds
            ):
                LOGGER.warning(
                    "pncp.walk_pages_budget_stop pages_read=%s page_cap=%s "
                    "budget=%.1fs items=%s",
                    pages_read,
                    page_cap,
                    budget_seconds,
                    len(items),
                )
                break
            try:
                page = fetch_page(pagina)
            except (PncpRateLimitError, PncpConnectionError, PncpError) as exc:
                LOGGER.warning(
                    "pncp.walk_pages_stop pagina=%s pages_read=%s error=%s",
                    pagina,
                    pages_read,
                    exc,
                )
                break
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
        q: str = "",
        uf: str | None,
        pagina: int,
        tamanho_pagina: int,
        codigo_modalidade: int | None,
        codigo_municipio_ibge: int | None = None,
        valor_minimo: float | int | str | None = None,
        valor_maximo: float | int | str | None = None,
        data_inicial: str | None = None,
        registro_preco: bool | None = None,
    ) -> dict[str, str | int]:
        """Params HTTP alinhados à UI/OpenAPI de `/contratacoes/proposta`.

        Nativos: `dataFinal`, `dataInicial`, `uf`, `codigoModalidadeContratacao`,
        `codigoMunicipioIbge`, `valorMinimo`/`valorMaximo`, `registroPreco`.
        `q` não é enviado (rota sem suporte — use `/api/search/`).
        """
        _ = q
        final = format_pncp_date(data_final)
        self._validate_pagination(pagina, tamanho_pagina)
        params: dict[str, str | int] = {
            "dataFinal": final,
            "pagina": pagina,
            "tamanhoPagina": tamanho_pagina,
        }
        start_raw = (data_inicial or "").strip()
        if start_raw:
            params["dataInicial"] = format_pncp_date(start_raw)
            if params["dataInicial"] > params["dataFinal"]:
                raise PncpError("dataInicial não pode ser posterior a dataFinal.")
        cleaned_uf = normalize_uf(uf)
        if cleaned_uf:
            params["uf"] = cleaned_uf
        if codigo_modalidade is not None:
            params["codigoModalidadeContratacao"] = int(codigo_modalidade)
        if codigo_municipio_ibge is not None:
            params["codigoMunicipioIbge"] = int(codigo_municipio_ibge)
        if valor_minimo is not None and str(valor_minimo).strip() != "":
            params["valorMinimo"] = _pncp_money_param(valor_minimo)
        if valor_maximo is not None and str(valor_maximo).strip() != "":
            params["valorMaximo"] = _pncp_money_param(valor_maximo)
        if registro_preco is True:
            params["registroPreco"] = "true"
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
        """GET com cache read-through, retries e backoff em HTTP 429 (corpo dict)."""
        body, source = self._get_json(url, params)
        if body is None:
            return None, source
        if isinstance(body, dict):
            return body, source
        raise PncpError("PNCP devolveu um JSON inesperado.")

    def _get_json(
        self, url: str, params: dict[str, str | int]
    ) -> tuple[dict | list | None, str]:
        """GET JSON (dict **ou** list) com cache, retries e backoff em 429."""
        last_retry_after: float | None = None
        attempts = self._max_retries + 1
        relocate_hops = 0
        attempt = 0
        while attempt < attempts:
            started = time.monotonic()
            try:
                response = self._session.get(
                    url,
                    params=params or None,
                    timeout=self._timeout,
                    headers={"Accept": "application/json"},
                )
            except requests.Timeout as exc:
                elapsed_ms = (time.monotonic() - started) * 1000.0
                LOGGER.error(
                    "pncp.http_timeout url=%s params=%s timeout=%.1fs elapsed_ms=%.0f",
                    url,
                    params,
                    self._timeout,
                    elapsed_ms,
                )
                cached = self._cached_json_payload(url, params)
                if cached is not None:
                    LOGGER.warning(
                        "pncp.timeout_fallback_cache url=%s params=%s timeout=%.1fs",
                        url,
                        params,
                        self._timeout,
                    )
                    return cached, "cache"
                raise PncpConnectionError(
                    "Tempo esgotado ao consultar o PNCP."
                ) from exc
            except requests.ConnectionError as exc:
                elapsed_ms = (time.monotonic() - started) * 1000.0
                LOGGER.error(
                    "pncp.http_connection_error url=%s params=%s elapsed_ms=%.0f error=%s",
                    url,
                    params,
                    elapsed_ms,
                    exc,
                )
                cached = self._cached_json_payload(url, params)
                if cached is not None:
                    LOGGER.warning("pncp.connection_fallback_cache url=%s params=%s", url, params)
                    return cached, "cache"
                raise PncpConnectionError(
                    "Falha de conexão com o servidor público do PNCP."
                ) from exc
            except requests.RequestException as exc:
                LOGGER.error(
                    "pncp.http_request_error url=%s params=%s error=%s",
                    url,
                    params,
                    exc,
                )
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
                attempt += 1
                continue

            elapsed_ms = (time.monotonic() - started) * 1000.0
            request_url = format_pncp_request_url(url, params)
            if response.status_code == 204 or not response.content:
                LOGGER.info(
                    "pncp.http_ok request_url=%s status=%s elapsed_ms=%.0f "
                    "raw_items=0 total=None",
                    request_url,
                    response.status_code,
                    elapsed_ms,
                )
                print(
                    f"[PNCP] GET {request_url} → raw_items=0 total=None "
                    f"status={response.status_code}",
                    flush=True,
                )
                return None, "live"
            if response.status_code in (301, 302, 307, 308):
                relocated = _relocated_endpoint_url(response, url)
                if relocated and relocated != url and relocate_hops < 2:
                    LOGGER.info(
                        "pncp.endpoint_relocated from=%s to=%s", url, relocated
                    )
                    url = relocated
                    relocate_hops += 1
                    # Não consome tentativa de retry — só troca o endpoint.
                    continue
                raise PncpError(
                    f"PNCP recusou a consulta (HTTP {response.status_code}).",
                    status_code=response.status_code,
                )
            if response.status_code != 200:
                LOGGER.error(
                    "pncp.http_reject request_url=%s status=%s elapsed_ms=%.0f",
                    request_url,
                    response.status_code,
                    elapsed_ms,
                )
                print(
                    f"[PNCP] GET {request_url} → REJECT status={response.status_code}",
                    flush=True,
                )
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
            if not isinstance(body, (dict, list)):
                raise PncpError("PNCP devolveu um JSON inesperado.")
            item_count = _payload_item_count(body)
            total_records = _payload_total_records(body)
            LOGGER.info(
                "pncp.http_ok request_url=%s status=200 elapsed_ms=%.0f "
                "raw_items=%s total=%s",
                request_url,
                elapsed_ms,
                item_count,
                total_records,
            )
            print(
                f"[PNCP] GET {request_url} → raw_items={item_count} "
                f"total={total_records}",
                flush=True,
            )
            self._store_json_cache(url, params, body)
            return body, "live"

        cached = self._cached_json_payload(url, params)
        if cached is not None:
            LOGGER.warning("pncp.rate_limit_fallback_cache url=%s params=%s", url, params)
            return cached, "cache"
        raise PncpRateLimitError(
            "PNCP limitou a taxa de consultas (HTTP 429).",
            retry_after=last_retry_after,
        )

    def _cached_payload(self, url: str, params: dict[str, str | int]) -> dict | None:
        cached = self._cached_json_payload(url, params)
        return cached if isinstance(cached, dict) else None

    def _cached_json_payload(
        self, url: str, params: dict[str, str | int]
    ) -> dict | list | None:
        if not self._use_cache or self._cache is None:
            return None
        envelope = self._cache.get(url, params)
        if envelope is None:
            return None
        if isinstance(envelope, dict) and envelope.get("__apex_list__") is True:
            data = envelope.get("data")
            return data if isinstance(data, list) else None
        return envelope

    def _store_cache(self, url: str, params: dict[str, str | int], payload: dict) -> None:
        self._store_json_cache(url, params, payload)

    def _store_json_cache(
        self, url: str, params: dict[str, str | int], payload: dict | list
    ) -> None:
        if not self._use_cache or self._cache is None:
            return
        if isinstance(payload, list):
            self._cache.put(url, params, {"__apex_list__": True, "data": payload})
        else:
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
    control = str(item.get("numeroControlePNCP") or "").strip()
    source_url = str(item.get("linkSistemaOrigem") or "").strip()
    if not source_url:
        source_url = edital_public_url_for_control(control)
    estimated_value, budget_secret = parse_estimated_money(
        item.get("valorTotalEstimado"),
        secret_flag=item.get("orcamentoSigiloso"),
    )
    return BiddingNotice(
        control_number=control,
        object_text=str(item.get("objetoCompra") or "").strip(),
        complementary_info=str(item.get("informacaoComplementar") or "").strip(),
        estimated_value=estimated_value,
        budget_secret=budget_secret,
        proposal_open_at=_as_datetime(item.get("dataAberturaProposta")),
        proposal_close_at=_as_datetime(item.get("dataEncerramentoProposta")),
        status_name=str(item.get("situacaoCompraNome") or "").strip(),
        modality_name=str(item.get("modalidadeNome") or "").strip(),
        agency_name=str(agency.get("razaoSocial") or "").strip(),
        uf=str(unit.get("ufSigla") or "").strip(),
        municipality=_municipality_from_payload(item, unit),
        source_url=source_url,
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
    control = str(
        item.get("numero_controle_pncp") or item.get("numeroControlePNCP") or ""
    ).strip()
    if not source_url:
        source_url = edital_public_url_for_control(control)
    matched = (query.strip(),) if query.strip() else ()
    raw_value = (
        item.get("valor_total_estimado")
        if item.get("valor_total_estimado") is not None
        else item.get("valorTotalEstimado")
    )
    estimated_value, budget_secret = parse_estimated_money(
        raw_value,
        secret_flag=item.get("orcamentoSigiloso")
        if item.get("orcamentoSigiloso") is not None
        else item.get("orcamento_sigiloso"),
    )
    return BiddingNotice(
        control_number=control,
        object_text=object_text,
        complementary_info=complementary,
        estimated_value=estimated_value,
        budget_secret=budget_secret,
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


_SIGILOSO_TOKEN_RE = re.compile(r"sigilos", re.IGNORECASE)


def _truthy_flag(value: object) -> bool:
    if value is True:
        return True
    if value is False or value is None:
        return False
    text = str(value).strip().casefold()
    return text in {"1", "true", "sim", "yes", "y", "s"}


def is_budget_secret_raw(value: object, *, secret_flag: object = None) -> bool:
    """Detecta orçamento sigiloso (Lei 14.133) a partir do payload PNCP."""
    if _truthy_flag(secret_flag):
        return True
    if isinstance(value, str) and _SIGILOSO_TOKEN_RE.search(value.strip()):
        return True
    return False


def parse_estimated_money(
    value: object,
    *,
    secret_flag: object = None,
) -> tuple[Decimal | None, bool]:
    """Parse de valor estimado PNCP com flag de sigilo.

    PNCP costuma enviar ``0`` / ``"Sigiloso"`` / ``orcamentoSigiloso=true`` quando
    o teto é oculto. Nesses casos devolvemos ``(None, True)`` para a UI não
    tratar como R$ 0,00 e para métricas não somarem zero falso.
    """
    secret = is_budget_secret_raw(value, secret_flag=secret_flag)
    if isinstance(value, str) and _SIGILOSO_TOKEN_RE.search(value.strip()):
        return None, True
    amount = _as_decimal(value)
    if secret:
        return None, True
    # Convenção PNCP: total/unitário 0 no edital publicado ≈ orçamento sigiloso.
    if amount is not None and amount == 0:
        return None, True
    return amount, False


def _as_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, str) and _SIGILOSO_TOKEN_RE.search(value.strip()):
        return None
    try:
        return Decimal(str(value).strip().replace(",", "."))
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
