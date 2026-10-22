"""Resumo executivo curto do objeto da licitação (Grok ou heurística)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from src.modules.grok_client import GrokClient, GrokError

LOGGER = logging.getLogger("src.modules.bidding.summary")

SummarySource = Literal["grok", "heuristic", "cache"]

SUMMARY_SYSTEM = (
    "Você resume objetos de licitação pública (TI) para a Apex Holding. "
    "Responda SOMENTE com uma frase executiva em português, no máximo 14 palavras. "
    "Foque em ação + quantidades + produtos (ex.: 'Aquisição de 10 notebooks e 5 All-in-One'). "
    "Sem aspas, sem markdown, sem explicar."
)
SUMMARY_MAX_TOKENS = 60
_MAX_SUMMARY_LEN = 96
_CACHE_NAME = "apex-holding-summary-cache"
_LOCK = threading.Lock()
_MEMORY: dict[str, tuple[float, str, SummarySource]] = {}

# Quantidade + produto (pt): "10 Notebooks", "5 All-in-One", "12 impressoras"
_QTY_PRODUCT = re.compile(
    r"(?P<qty>\d{1,5})\s*"
    r"(?P<product>"
    r"all[-\s]?in[-\s]?ones?|notebooks?|computadores?|desktops?|"
    r"nobreaks?|no[-\s]?breaks?|impressoras?(?:\s+multifuncionais?)?|"
    r"monitores?|servidores?|workstations?|estações?\s+de\s+trabalho|"
    r"licenças?(?:\s+de\s+software)?|equipamentos?(?:\s+de\s+ti)?"
    r")",
    re.IGNORECASE,
)
_ACTION = re.compile(
    r"^(?P<action>"
    r"aquisi[cç][aã]o|fornecimento|contrata[cç][aã]o|"
    r"compra|renova[cç][aã]o|registro\s+de\s+pre[cç]os?"
    r")\s+(?:de\s+|do\s+|da\s+|dos\s+|das\s+)?",
    re.IGNORECASE,
)
_NOISE = re.compile(
    r"\b(?:conforme|nos\s+termos|edital|preg[aã]o|anexo|secretaria|"
    r"munic[ií]pio|para\s+(?:atender|uso|fins)|visando|"
    r"laborat[oó]rios?|escolas?|unidades?)\b.*$",
    re.IGNORECASE,
)
_WS = re.compile(r"\s+")


class ExecutiveSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    source: SummarySource
    cache_hit: bool = False


def summarize_object(
    object_text: str,
    *,
    grok_client: GrokClient | None = None,
    use_grok: bool | None = None,
    use_cache: bool = True,
) -> ExecutiveSummary:
    """Gera resumo executivo curto; Grok quando disponível, senão heurística.

    A listagem permanece rápida: por padrão Grok só roda se
    `APEX_SUMMARY_GROK=1` (ou `use_grok=True`) e houver cliente/chave.
    Resultados são cacheados em memória + disco quando `use_cache`.
    """
    cleaned = _normalize(object_text)
    if not cleaned:
        return ExecutiveSummary(text="Objeto não informado", source="heuristic")

    key = _cache_key(cleaned)
    if use_cache:
        hit = _cache_get(key)
        if hit is not None:
            text, source = hit
            return ExecutiveSummary(text=text, source="cache", cache_hit=True)

    want_grok = _resolve_use_grok(use_grok)
    if want_grok and grok_client is not None:
        try:
            text = _summarize_with_grok(cleaned, grok_client)
            summary = ExecutiveSummary(text=text, source="grok")
            if use_cache:
                _cache_put(key, summary.text, "grok")
            return summary
        except (GrokError, OSError, ValueError) as exc:
            LOGGER.info("summary.grok_fallback error=%s", exc)

    text = summarize_object_heuristic(cleaned)
    summary = ExecutiveSummary(text=text, source="heuristic")
    if use_cache:
        _cache_put(key, summary.text, "heuristic")
    return summary


def summarize_object_heuristic(object_text: str) -> str:
    """Parser inteligente: quantidades + produtos, senão frase enxuta."""
    cleaned = _normalize(object_text)
    if not cleaned:
        return "Objeto não informado"

    qty_bits = _extract_qty_products(cleaned)
    action = _extract_action(cleaned)

    if qty_bits:
        joined = " e ".join(qty_bits)
        draft = f"{action} de {joined}" if action else joined
        # Capitaliza ação se veio do regex em minúsculas
        draft = _title_action(draft)
        return _clip(draft, _MAX_SUMMARY_LEN)

    # Remove cauda burocrática e monta frase curta.
    core = _NOISE.sub("", cleaned).strip(" .;,:-")
    core = _WS.sub(" ", core).strip()
    if not core:
        core = cleaned
    if action and not _ACTION.match(core):
        core = f"{action} de {core}"
    core = _title_action(core)
    return _clip(core, _MAX_SUMMARY_LEN)


def clear_summary_cache() -> None:
    """Limpa cache em memória e em disco (testes)."""
    with _LOCK:
        _MEMORY.clear()
    root = _cache_dir()
    if root.is_dir():
        for path in root.glob("*.json"):
            try:
                path.unlink()
            except OSError:
                pass


def _summarize_with_grok(object_text: str, client: GrokClient) -> str:
    prompt = (
        "Objeto da licitação:\n"
        f"{object_text[:1200]}\n\n"
        "Resumo executivo (uma linha):"
    )
    completion = client.complete(
        prompt,
        system=SUMMARY_SYSTEM,
        max_completion_tokens=SUMMARY_MAX_TOKENS,
    )
    text = (completion.text or "").strip().strip('"').strip("'")
    text = _WS.sub(" ", text)
    if not text:
        raise GrokError("Resumo Grok vazio.")
    return _clip(text, _MAX_SUMMARY_LEN)


def _extract_qty_products(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _QTY_PRODUCT.finditer(text):
        qty = match.group("qty")
        product = _pretty_product(match.group("product"))
        token = f"{qty} {product}"
        key = token.casefold()
        if key in seen:
            continue
        seen.add(key)
        found.append(token)
        if len(found) >= 4:
            break
    return found


def _extract_action(text: str) -> str | None:
    match = _ACTION.match(text)
    if not match:
        return None
    raw = match.group("action")
    # Forma canônica acentuada para exibição
    mapping = {
        "aquisicao": "Aquisição",
        "aquisição": "Aquisição",
        "fornecimento": "Fornecimento",
        "contratacao": "Contratação",
        "contratação": "Contratação",
        "compra": "Compra",
        "renovacao": "Renovação",
        "renovação": "Renovação",
        "registro de precos": "Registro de preços",
        "registro de preços": "Registro de preços",
    }
    # fold accents for lookup
    from src.modules.bidding.filters import fold_text

    return mapping.get(fold_text(raw), raw[:1].upper() + raw[1:].lower())


def _pretty_product(raw: str) -> str:
    compact = _WS.sub(" ", raw.strip())
    lower = compact.casefold()
    aliases = {
        "all in one": "All-in-One",
        "all-in-one": "All-in-One",
        "all-in-ones": "All-in-One",
        "notebook": "Notebook",
        "notebooks": "Notebooks",
        "computador": "Computador",
        "computadores": "Computadores",
        "desktop": "Desktop",
        "desktops": "Desktops",
        "nobreak": "Nobreak",
        "nobreaks": "Nobreaks",
        "no break": "Nobreak",
        "no-break": "Nobreak",
        "impressora": "Impressora",
        "impressoras": "Impressoras",
        "impressoras multifuncionais": "Impressoras multifuncionais",
        "monitor": "Monitor",
        "monitores": "Monitores",
        "servidor": "Servidor",
        "servidores": "Servidores",
        "workstation": "Workstation",
        "workstations": "Workstations",
        "estação de trabalho": "Estação de trabalho",
        "estações de trabalho": "Estações de trabalho",
        "licença": "Licença",
        "licenças": "Licenças",
        "licença de software": "Licença de software",
        "licenças de software": "Licenças de software",
        "equipamento": "Equipamento",
        "equipamentos": "Equipamentos",
        "equipamento de ti": "Equipamento de TI",
        "equipamentos de ti": "Equipamentos de TI",
    }
    from src.modules.bidding.filters import fold_text

    return aliases.get(fold_text(compact), compact[:1].upper() + compact[1:])


def _title_action(text: str) -> str:
    if not text:
        return text
    return text[0].upper() + text[1:]


def _normalize(text: str) -> str:
    return _WS.sub(" ", (text or "").strip())


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text.rstrip(" .,;")
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return (cut or text[: limit - 1]).rstrip(" .,;") + "…"


def _resolve_use_grok(flag: bool | None) -> bool:
    if flag is not None:
        return flag
    return (os.getenv("APEX_SUMMARY_GROK") or "").strip().casefold() in (
        "1",
        "true",
        "yes",
        "on",
    )


def _cache_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cache_dir() -> Path:
    override = (os.getenv("APEX_SUMMARY_CACHE_DIR") or "").strip()
    if override:
        path = Path(override)
    else:
        path = Path(tempfile.gettempdir()) / _CACHE_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ttl_seconds() -> float:
    raw = (os.getenv("APEX_SUMMARY_CACHE_TTL") or "86400").strip()
    try:
        return max(60.0, float(raw))
    except ValueError:
        return 86400.0


def _cache_get(key: str) -> tuple[str, SummarySource] | None:
    now = time.time()
    with _LOCK:
        mem = _MEMORY.get(key)
        if mem is not None:
            expires, text, source = mem
            if expires > now:
                return text, source
            _MEMORY.pop(key, None)
    path = _cache_dir() / f"{key}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        expires = float(payload.get("expires_at") or 0)
        text = str(payload.get("text") or "").strip()
        source = str(payload.get("source") or "heuristic")
        if expires <= now or not text:
            path.unlink(missing_ok=True)
            return None
        if source not in ("grok", "heuristic", "cache"):
            source = "heuristic"
        with _LOCK:
            _MEMORY[key] = (expires, text, source)  # type: ignore[arg-type]
        return text, source  # type: ignore[return-value]
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _cache_put(key: str, text: str, source: SummarySource) -> None:
    expires = time.time() + _ttl_seconds()
    with _LOCK:
        _MEMORY[key] = (expires, text, source)
    path = _cache_dir() / f"{key}.json"
    payload = {
        "text": text,
        "source": source,
        "expires_at": expires,
    }
    try:
        path.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as exc:
        LOGGER.debug("summary.cache_write_failed error=%s", exc)
