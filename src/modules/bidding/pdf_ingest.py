"""Ingestão de anexos PDF do PNCP (Termo de Referência / Edital).

Baixa o TR oficial e extrai texto para a Auditoria Grok — sem o PDF,
prazos/local/pagamento ficam como «não informado no edital».
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from src.modules.bidding.filters import fold_text
from src.modules.bidding.pncp_client import PncpAttachment

LOGGER = logging.getLogger("src.modules.bidding.pdf_ingest")

# Limite de caracteres enviados ao Grok (cabe no contexto sem estourar tokens).
MAX_PDF_CHARS = 28_000
DOWNLOAD_TIMEOUT = 45.0

_TR_HINTS = (
    "termo de referencia",
    "termo de referência",
    "termo referencia",
    "tr ",
    " t.r",
    "especificacao tecnica",
    "especificação técnica",
    "projeto basico",
    "projeto básico",
)
_EDITAL_HINTS = (
    "edital",
    "aviso de contratacao",
    "aviso de contratação",
)
_PDF_HINTS = ("pdf", ".pdf", "application/pdf")


@dataclass(frozen=True)
class PdfIngestResult:
    """Resultado da leitura do anexo de referência."""

    ok: bool
    text: str = ""
    attachment_title: str = ""
    attachment_url: str = ""
    char_count: int = 0
    error: str | None = None

    @property
    def analyzed(self) -> bool:
        return self.ok and bool(self.text.strip())


def pick_reference_attachment(
    attachments: list[PncpAttachment] | tuple[PncpAttachment, ...] | None,
) -> PncpAttachment | None:
    """Escolhe TR > Edital > primeiro PDF disponível."""
    if not attachments:
        return None
    scored: list[tuple[int, int, PncpAttachment]] = []
    for index, att in enumerate(attachments):
        blob = fold_text(f"{att.title} {att.document_type} {att.url}")
        score = 0
        if any(h in blob for h in _TR_HINTS):
            score += 100
        if any(h in blob for h in _EDITAL_HINTS):
            score += 40
        if any(h in blob for h in _PDF_HINTS) or _looks_like_pdf_url(att.url):
            score += 20
        if att.url:
            score += 5
        scored.append((score, -index, att))
    scored.sort(reverse=True)
    best_score, _, best = scored[0]
    if best_score <= 0 and not best.url:
        return None
    return best


def extract_pdf_text(data: bytes, *, max_chars: int = MAX_PDF_CHARS) -> str:
    """Extrai texto de bytes PDF via pypdf."""
    if not data:
        return ""
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "Dependência pypdf ausente — instale requirements.txt."
        ) from exc

    reader = PdfReader(BytesIO(data))
    chunks: list[str] = []
    total = 0
    for page in reader.pages:
        try:
            page_text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 — página corrompida
            continue
        page_text = _normalize_extracted_text(page_text)
        if not page_text:
            continue
        chunks.append(page_text)
        total += len(page_text)
        if total >= max_chars:
            break
    text = "\n\n".join(chunks).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0].strip() + "…"
    return text


def download_attachment_bytes(
    url: str,
    *,
    session: Any | None = None,
    timeout: float = DOWNLOAD_TIMEOUT,
) -> bytes:
    """GET binário do anexo PNCP."""
    import requests

    href = (url or "").strip()
    if not href:
        raise ValueError("URL do anexo ausente.")
    sess = session or requests.Session()
    response = sess.get(
        href,
        timeout=timeout,
        headers={"Accept": "application/pdf,*/*"},
        allow_redirects=True,
    )
    if response.status_code >= 400:
        raise RuntimeError(
            f"Falha ao baixar anexo (HTTP {response.status_code}): {href}"
        )
    return response.content or b""


def ingest_reference_pdf(
    attachments: list[PncpAttachment] | tuple[PncpAttachment, ...] | None,
    *,
    session: Any | None = None,
    max_chars: int = MAX_PDF_CHARS,
) -> PdfIngestResult:
    """Seleciona, baixa e extrai o Termo de Referência / Edital PDF."""
    chosen = pick_reference_attachment(attachments)
    if chosen is None:
        return PdfIngestResult(
            ok=False,
            error="Nenhum anexo PDF (TR/Edital) listado no PNCP.",
        )
    try:
        raw = download_attachment_bytes(
            chosen.url, session=session, timeout=DOWNLOAD_TIMEOUT
        )
    except Exception as exc:  # noqa: BLE001
        LOGGER.info(
            "pdf_ingest.download_failed title=%s error=%s",
            chosen.title,
            exc,
        )
        return PdfIngestResult(
            ok=False,
            attachment_title=chosen.title,
            attachment_url=chosen.url,
            error=f"Download do PDF falhou: {exc}",
        )
    if not raw:
        return PdfIngestResult(
            ok=False,
            attachment_title=chosen.title,
            attachment_url=chosen.url,
            error="Anexo vazio (0 bytes).",
        )
    if not _looks_like_pdf_bytes(raw) and not _looks_like_pdf_url(chosen.url):
        # Alguns endpoints PNCP devolvem JSON de erro com 200.
        preview = raw[:80].decode("utf-8", errors="replace")
        return PdfIngestResult(
            ok=False,
            attachment_title=chosen.title,
            attachment_url=chosen.url,
            error=f"Conteúdo não parece PDF ({preview!r}).",
        )
    try:
        text = extract_pdf_text(raw, max_chars=max_chars)
    except Exception as exc:  # noqa: BLE001
        LOGGER.info(
            "pdf_ingest.extract_failed title=%s error=%s",
            chosen.title,
            exc,
        )
        return PdfIngestResult(
            ok=False,
            attachment_title=chosen.title,
            attachment_url=chosen.url,
            error=f"Extração de texto falhou: {exc}",
        )
    if not text.strip():
        return PdfIngestResult(
            ok=False,
            attachment_title=chosen.title,
            attachment_url=chosen.url,
            error="PDF sem texto extraível (possivelmente escaneado/imagem).",
        )
    return PdfIngestResult(
        ok=True,
        text=text,
        attachment_title=chosen.title,
        attachment_url=chosen.url,
        char_count=len(text),
    )


def _looks_like_pdf_url(url: str) -> bool:
    lowered = (url or "").casefold()
    return ".pdf" in lowered or "/arquivos/" in lowered


def _looks_like_pdf_bytes(data: bytes) -> bool:
    return bool(data) and data[:5] == b"%PDF-"


def _normalize_extracted_text(text: str) -> str:
    cleaned = (text or "").replace("\x00", " ")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()
