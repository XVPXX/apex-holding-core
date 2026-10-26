"""Copiloto Tático — análise profunda de um edital a partir de link/ID PNCP.

Pipeline: parse → compra PNCP → itens/anexos → arbitragem local → auditoria Grok.
Não depende do Radar nem de macros de interesse.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from src.modules.bidding.analyzer import (
    EditalAudit,
    audit_edital_margin,
    merge_audit_with_local,
)
from src.modules.bidding.dashboard import (
    NoticeDetail,
    detail_path_for,
    remember_notices,
    serialize_notice_detail,
)
from src.modules.bidding.db_cache import BiddingDbCache
from src.modules.bidding.market_matcher import (
    arbitration_from_audit,
    build_arbitration_panel,
    panel_to_dict,
)
from src.modules.bidding.pdf_ingest import PdfIngestResult, ingest_reference_pdf
from src.modules.bidding.pncp_client import (
    BiddingNotice,
    PncpAttachment,
    PncpClient,
    PncpError,
    parse_pncp_reference,
)
from src.modules.grok_client import GrokClient, GrokError

LOGGER = logging.getLogger("src.modules.bidding.edital_copilot")


@dataclass(frozen=True)
class CopilotProcessResult:
    """Resultado do processamento automatizado do Copiloto."""

    control_number: str
    detail_path: str
    detail: NoticeDetail
    notice: BiddingNotice
    attachments: list[PncpAttachment] = field(default_factory=list)
    audit: EditalAudit | None = None
    arbitration: dict[str, Any] = field(default_factory=dict)
    grok_ok: bool = False
    grok_error: str | None = None
    source: str = "live"
    pdf_analyzed: bool = False
    pdf_attachment_title: str = ""
    pdf_error: str | None = None

    def to_api_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "ok": True,
            "control_number": self.control_number,
            "detail_path": self.detail_path,
            "source": self.source,
            "detail": self.detail.model_dump(mode="json"),
            "attachments": [a.model_dump(mode="json") for a in self.attachments],
            "arbitration": self.arbitration,
            "grok_ok": self.grok_ok,
            "grok_error": self.grok_error,
            "pdf_analyzed": self.pdf_analyzed,
            "pdf_attachment_title": self.pdf_attachment_title,
            "pdf_error": self.pdf_error,
        }
        if self.audit is not None:
            body["audit"] = self.audit.model_dump(mode="json")
        else:
            body["audit"] = None
        return body


def normalize_pncp_input(raw: str) -> str:
    """Limpa colagem de link/ID (aspas, espaços, tracking)."""
    text = (raw or "").strip().strip("\"'")
    text = text.replace("\u00a0", " ").strip()
    return text


def resolve_control_from_input(raw: str) -> str:
    """Extrai um identificador utilizável (controle ou cnpj/ano/seq via URL)."""
    text = normalize_pncp_input(raw)
    if not text:
        raise PncpError(
            "Informe o link do PNCP ou o ID da contratação "
            "(ex.: 00161847000158-1-000005/2026)."
        )
    parts = parse_pncp_reference(text)
    if parts is None:
        raise PncpError(
            "Não reconheci o link/ID do PNCP. "
            "Cole a URL (ex.: https://pncp.gov.br/editais/CNPJ/ANO/SEQ) "
            "ou o número de controle completo."
        )
    if parts.modality is not None:
        return (
            f"{parts.cnpj}-{parts.modality}-"
            f"{parts.sequencial:06d}/{parts.ano}"
        )
    # URL sem modalidade — devolve chave cnpj/ano/seq para a API de compra.
    return f"{parts.cnpj}/{parts.ano}/{parts.sequencial}"


def fetch_notice_for_copilot(
    raw_input: str,
    *,
    pncp_client: PncpClient | None = None,
) -> tuple[BiddingNotice, list[PncpAttachment], str]:
    """Consulta a API pública do PNCP e devolve notice + anexos.

    Aceita URL ``pncp.gov.br/editais/...`` (com ou sem ``/app``) e o ID
    ``cnpj-modalidade-sequencial/ano``. Usa ``resolver_contratacao`` (compra
    com fallback para `/api/search`) porque a API de compra costuma timeout.
    """
    text = normalize_pncp_input(raw_input)
    parts = parse_pncp_reference(text)
    if parts is None:
        raise PncpError(
            "Não reconheci o link/ID do PNCP. "
            "Cole a URL (ex.: https://pncp.gov.br/editais/CNPJ/ANO/SEQ) "
            "ou o número de controle (ex.: 00161847000158-1-000005/2026)."
        )
    client = pncp_client or PncpClient(use_cache=True)
    notice = client.resolver_contratacao(
        cnpj=parts.cnpj,
        ano=parts.ano,
        sequencial=parts.sequencial,
    )
    attachments: list[PncpAttachment] = []
    try:
        attachments = client.consultar_arquivos(
            cnpj=parts.cnpj,
            ano=parts.ano,
            sequencial=parts.sequencial,
        )
    except Exception as exc:  # pragma: no cover - soft (timeout comum)
        LOGGER.info("copilot.attachments_skip error=%s", exc)
    remember_notices([notice])
    return notice, attachments, "live"


def process_edital_analysis(
    raw_input: str,
    *,
    pncp_client: PncpClient | None = None,
    grok_client: GrokClient | None = None,
    run_grok: bool = True,
    db_cache: BiddingDbCache | None = None,
) -> CopilotProcessResult:
    """Pipeline completo: PNCP → cotação local → auditoria Grok → dossiê."""
    notice, attachments, source = fetch_notice_for_copilot(
        raw_input, pncp_client=pncp_client
    )
    client = pncp_client or PncpClient(use_cache=True)

    official_items = None
    try:
        official_items = client.consultar_itens(notice.control_number)
    except Exception as exc:  # pragma: no cover - soft
        LOGGER.debug("copilot.itens_skip error=%s", exc)

    local_panel = build_arbitration_panel(
        notice,
        official_items=official_items,
    )
    arbitration = panel_to_dict(local_panel)

    # Ingestão obrigatória do TR/Edital PDF para a auditoria Grok.
    pdf_result: PdfIngestResult = ingest_reference_pdf(
        attachments,
        session=getattr(client, "_session", None),
    )
    if not pdf_result.ok:
        LOGGER.info(
            "copilot.pdf_ingest_miss control=%s error=%s",
            notice.control_number,
            pdf_result.error,
        )

    audit: EditalAudit | None = None
    grok_ok = False
    grok_error: str | None = None

    if run_grok and grok_client is not None:
        try:
            line_bits = []
            for line in (local_panel.line_items or [])[:8]:
                name = getattr(line, "official_description", None) or getattr(
                    line, "product_key", "item"
                )
                line_bits.append(
                    f"{name}: margem={getattr(line, 'margin_pct', None)}"
                )
            arb_summary = (
                f"viabilidade={local_panel.viability_label}; "
                f"margem_lote={local_panel.estimated_gross_margin_pct}; "
                f"custo={local_panel.estimated_acquisition_cost}; "
                + "; ".join(line_bits)
            )
            audit = audit_edital_margin(
                notice,
                grok_client,
                market_estimate=local_panel.estimated_acquisition_cost,
                local_margin_pct=local_panel.estimated_gross_margin_pct,
                local_cost=local_panel.estimated_acquisition_cost,
                arbitration_summary=arb_summary,
                pdf_text=pdf_result.text if pdf_result.analyzed else "",
                pdf_attachment_title=pdf_result.attachment_title,
                pdf_analyzed=pdf_result.analyzed,
                pdf_error=pdf_result.error,
            )
            audit = merge_audit_with_local(
                audit,
                local_margin_pct=local_panel.estimated_gross_margin_pct,
                local_cost=local_panel.estimated_acquisition_cost,
                local_viability=str(local_panel.viability or ""),
            )
            grok_ok = bool(audit.ok)
            if not audit.ok:
                grok_error = audit.error
            else:
                panel = arbitration_from_audit(notice, audit)
                if local_panel.line_items:
                    arbitration = panel_to_dict(local_panel)
                else:
                    arbitration = panel_to_dict(panel)
        except GrokError as exc:
            grok_error = str(exc)
            LOGGER.warning("copilot.grok_failed error=%s", exc)
        except Exception as exc:  # pragma: no cover
            grok_error = str(exc)
            LOGGER.warning("copilot.audit_failed error=%s", exc)
    elif run_grok and grok_client is None:
        grok_error = (
            "XAI_API_KEY não configurada — dossiê gerado com arbitragem local."
        )

    detail = serialize_notice_detail(
        notice,
        source="live",
        pncp_client=client,
        official_items=official_items,
        arbitration=local_panel,
    )
    if arbitration:
        detail = detail.model_copy(update={"arbitration": arbitration})

    # Persiste dossiê local (PDF + itens + arbitragem) para auditorias sem PNCP.
    cache = db_cache if db_cache is not None else _safe_db_cache()
    if cache is not None:
        try:
            items_payload = [
                item.model_dump(mode="json") for item in (official_items or [])
            ]
            cache.save_edital_dossier(
                notice.control_number,
                pdf_text=pdf_result.text if pdf_result.analyzed else "",
                pdf_attachment_title=pdf_result.attachment_title,
                pdf_analyzed=pdf_result.analyzed,
                pdf_error=None if pdf_result.analyzed else pdf_result.error,
                official_items=items_payload,
                arbitration=arbitration,
                audit=audit.model_dump(mode="json") if audit is not None else None,
            )
            cache.upsert_notices([notice])
        except Exception as exc:  # pragma: no cover
            LOGGER.warning("copilot.dossier_cache_write_failed error=%s", exc)

    return CopilotProcessResult(
        control_number=notice.control_number,
        detail_path=detail_path_for(notice.control_number),
        detail=detail,
        notice=notice,
        attachments=attachments,
        audit=audit,
        arbitration=arbitration,
        grok_ok=grok_ok,
        grok_error=grok_error,
        source=source,
        pdf_analyzed=pdf_result.analyzed,
        pdf_attachment_title=pdf_result.attachment_title,
        pdf_error=None if pdf_result.analyzed else pdf_result.error,
    )


def _safe_db_cache() -> BiddingDbCache | None:
    try:
        return BiddingDbCache()
    except Exception:  # pragma: no cover
        return None
