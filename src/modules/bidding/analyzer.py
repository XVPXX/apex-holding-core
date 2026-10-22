"""Análise executiva de viabilidade e margem das oportunidades de TI."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from src.modules.bidding.pncp_client import BiddingNotice
from src.modules.grok_client import GrokClient

ANALYSIS_SYSTEM = (
    "Você é o analista de licitações da Apex Holding. "
    "O escopo comercial é informática e suprimentos de TI: notebooks, computadores, "
    "nobreaks, impressoras, licenças de software e equipamentos de TI. "
    "Produza uma análise executiva de viabilidade e margem, em português, "
    "usando somente os dados recebidos. Não invente preços, prazos ou concorrentes."
)
ANALYSIS_MAX_TOKENS = 800
_OBJECT_LIMIT = 400


class AnalyzerError(RuntimeError):
    """Não há oportunidades suficientes para a análise."""


class BiddingAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    completion_id: str
    opportunities: list[BiddingNotice]


def analyze_opportunities(
    opportunities: list[BiddingNotice],
    xai_client: GrokClient,
) -> BiddingAnalysis:
    """Envia as melhores oportunidades ativas ao cliente x.ai (Grok)."""
    if not opportunities:
        raise AnalyzerError("Nenhuma oportunidade ativa de TI para analisar.")
    completion = xai_client.complete(
        build_analysis_prompt(opportunities),
        system=ANALYSIS_SYSTEM,
        max_completion_tokens=ANALYSIS_MAX_TOKENS,
    )
    return BiddingAnalysis(
        text=completion.text.strip(),
        model=completion.model,
        completion_id=completion.id,
        opportunities=list(opportunities),
    )


def build_analysis_prompt(opportunities: list[BiddingNotice]) -> str:
    lines = [
        "Analise a viabilidade e a margem estimada de cada oportunidade abaixo.",
        "Para cada item, indique: viabilidade (alta, média ou baixa), premissa de margem e o principal risco.",
        "",
    ]
    for index, notice in enumerate(opportunities, start=1):
        value = (
            f"{notice.estimated_value:.2f}"
            if notice.estimated_value is not None
            else "não informado"
        )
        close_at = (
            notice.proposal_close_at.isoformat(timespec="minutes")
            if notice.proposal_close_at
            else "não informado"
        )
        lines.append(
            "\n".join(
                [
                    f"{index}. Controle: {notice.control_number or 'não informado'}",
                    f"Órgão: {notice.agency_name or 'não informado'} / {notice.uf or 'UF não informada'}",
                    f"Modalidade: {notice.modality_name or 'não informada'}",
                    f"Valor estimado: {value}",
                    f"Encerramento das propostas: {close_at}",
                    f"Termos: {', '.join(notice.matched_terms) or 'não identificados'}",
                    f"Objeto: {_clip(notice.object_text)}",
                ]
            )
        )
    return "\n".join(lines)


def render_report(
    *,
    data_inicial: str,
    data_final: str,
    scanned: int,
    matched: int,
    analysis: BiddingAnalysis | None,
    truncated: bool = False,
) -> str:
    """Relatório consolidado publicado no canal de logs."""
    header = [
        f"Período: {data_inicial} a {data_final}",
        f"Contratações lidas: {scanned}",
        f"Oportunidades de TI ativas: {matched}",
    ]
    if truncated:
        header.append("A varredura parou no teto de páginas do PNCP.")
    if analysis is None:
        header.append(
            "Nenhuma contratação ativa de informática ou suprimentos de TI neste período."
        )
        return "\n".join(header)

    lines = header + ["", analysis.text or "_O Grok não devolveu texto._", "", "Oportunidades:"]
    for notice in analysis.opportunities:
        value = (
            f"R$ {notice.estimated_value:.2f}"
            if notice.estimated_value is not None
            else "valor não informado"
        )
        terms = ", ".join(notice.matched_terms)
        lines.append(
            f"• `{notice.control_number or 'sem controle'}` — {notice.agency_name or 'órgão não informado'}"
            f"/{notice.uf or '-'} — {value} — {terms}"
        )
    if analysis.model:
        lines.append(f"\n`{analysis.model}` · `{analysis.completion_id}`")
    return "\n".join(lines)


def _clip(text: str, limit: int = _OBJECT_LIMIT) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned or "não informado"
    return cleaned[: limit - 1] + "…"
