"""Análise executiva de viabilidade e margem das oportunidades de TI."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from pydantic import BaseModel, ConfigDict

from src.modules.bidding.pncp_client import BiddingNotice
from src.modules.grok_client import GrokClient, GrokError

ANALYSIS_SYSTEM = (
    "Você é o analista de licitações da Apex Holding. "
    "O escopo comercial é informática e suprimentos de TI: notebooks, computadores, "
    "nobreaks, impressoras, licenças de software e equipamentos de TI. "
    "Produza uma análise executiva de viabilidade e margem, em português, "
    "usando somente os dados recebidos. Não invente preços, prazos ou concorrentes."
)
ANALYSIS_MAX_TOKENS = 800
AUDIT_SYSTEM = (
    "Você é o analista de editais da Apex Holding (TI e suprimentos de informática). "
    "Responda SOMENTE com JSON válido (sem markdown), em português. "
    "Não invente exigências ou prazos ausentes no texto; use 'não informado no edital' "
    "quando faltar dado. Extraia quantidades unitárias do objeto (ex.: 10 impressoras, 5 HDs). "
    "Para market_estimate_brl, calcule Custo Total = Σ (Quantidade × Preço Unitário de Mercado) "
    "em BRL; se for impossível, use null. "
    "Margem Bruta % = ((Valor Total Edital − Custo Total) / Valor Total Edital) × 100."
)
AUDIT_MAX_TOKENS = 900
_OBJECT_LIMIT = 400
_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


class AnalyzerError(RuntimeError):
    """Não há oportunidades suficientes para a análise."""


class BiddingAnalysis(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    completion_id: str
    opportunities: list[BiddingNotice]


class EditalAudit(BaseModel):
    """Auditoria pontual de um edital: 3 pontos críticos + margem estimada."""

    model_config = ConfigDict(frozen=True)

    control_number: str
    requisitos_tecnicos: str
    prazos_entrega: str
    riscos: str
    max_bid_value: Decimal | None = None
    market_estimate: Decimal | None = None
    estimated_margin_pct: Decimal | None = None
    margin_note: str = ""
    model: str = ""
    completion_id: str = ""
    raw_text: str = ""
    ok: bool = True
    error: str | None = None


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


def audit_edital_margin(
    notice: BiddingNotice,
    xai_client: GrokClient,
    *,
    market_estimate: Decimal | None = None,
) -> EditalAudit:
    """Resume o edital em 3 pontos e calcula margem (valor máximo vs mercado)."""
    try:
        completion = xai_client.complete(
            build_audit_prompt(notice, market_estimate=market_estimate),
            system=AUDIT_SYSTEM,
            max_completion_tokens=AUDIT_MAX_TOKENS,
        )
    except GrokError as exc:
        return EditalAudit(
            control_number=notice.control_number,
            requisitos_tecnicos="",
            prazos_entrega="",
            riscos="",
            max_bid_value=notice.estimated_value,
            market_estimate=market_estimate,
            ok=False,
            error=str(exc),
        )

    parsed = parse_audit_response(
        completion.text,
        notice=notice,
        market_estimate=market_estimate,
    )
    return parsed.model_copy(
        update={
            "model": completion.model,
            "completion_id": completion.id,
            "raw_text": completion.text.strip(),
        }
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


def build_audit_prompt(
    notice: BiddingNotice,
    *,
    market_estimate: Decimal | None = None,
) -> str:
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
    open_at = (
        notice.proposal_open_at.isoformat(timespec="minutes")
        if notice.proposal_open_at
        else "não informado"
    )
    market_line = (
        f"{market_estimate:.2f}"
        if market_estimate is not None
        else "não fornecido — estime com base no objeto"
    )
    return "\n".join(
        [
            "Audite o edital abaixo e devolva JSON com exatamente estas chaves:",
            '{',
            '  "requisitos_tecnicos": "string",',
            '  "prazos_entrega": "string",',
            '  "riscos": "string",',
            '  "item_quantities": [{"product": "string", "quantity": number}],',
            '  "market_estimate_brl": number|null,',
            '  "margin_note": "string"',
            "}",
            "",
            "Os três campos de texto devem ser os pontos críticos da auditoria "
            "(Requisitos Técnicos, Prazos de Entrega, Riscos), objetivos e acionáveis.",
            "Em item_quantities, liste produtos e quantidades extraídos do objeto "
            "(ex.: impressoras=10, HDs=5). "
            "market_estimate_brl = Custo Total = Σ (Qtd × Preço Unitário). "
            "Se market_estimate_brl for fornecido pelo usuário, preserve-o; caso contrário estime.",
            "",
            f"Controle PNCP: {notice.control_number or 'não informado'}",
            f"Órgão: {notice.agency_name or 'não informado'} / {notice.uf or '-'}",
            f"Modalidade: {notice.modality_name or 'não informada'}",
            f"Status: {notice.status_name or 'não informado'}",
            f"Valor máximo/estimado do edital (BRL): {value}",
            f"Estimativa de mercado fornecida (BRL): {market_line}",
            f"Abertura das propostas: {open_at}",
            f"Encerramento das propostas: {close_at}",
            f"Termos: {', '.join(notice.matched_terms) or 'não identificados'}",
            f"Objeto: {_clip(notice.object_text, 1200)}",
            f"Complementar: {_clip(notice.complementary_info, 600)}",
        ]
    )


def parse_audit_response(
    text: str,
    *,
    notice: BiddingNotice,
    market_estimate: Decimal | None = None,
) -> EditalAudit:
    """Extrai JSON do Grok e calcula margem estimada."""
    data = _extract_json(text)
    if data is None:
        # Fallback: trata o texto livre como riscos e deixa os demais vazios.
        return EditalAudit(
            control_number=notice.control_number,
            requisitos_tecnicos="não estruturado pela IA",
            prazos_entrega="não estruturado pela IA",
            riscos=(text or "").strip() or "resposta vazia do modelo",
            max_bid_value=notice.estimated_value,
            market_estimate=market_estimate,
            estimated_margin_pct=compute_margin_pct(notice.estimated_value, market_estimate),
            margin_note="Resposta do modelo não veio em JSON; margem usa só os valores numéricos disponíveis.",
            ok=True,
        )

    requisitos = str(data.get("requisitos_tecnicos") or "").strip() or "não informado no edital"
    prazos = str(data.get("prazos_entrega") or "").strip() or "não informado no edital"
    riscos = str(data.get("riscos") or "").strip() or "não informado no edital"
    note = str(data.get("margin_note") or "").strip()

    resolved_market = market_estimate
    if resolved_market is None:
        resolved_market = _as_decimal(data.get("market_estimate_brl"))

    margin = compute_margin_pct(notice.estimated_value, resolved_market)
    if not note:
        note = _default_margin_note(notice.estimated_value, resolved_market, margin)

    return EditalAudit(
        control_number=notice.control_number,
        requisitos_tecnicos=requisitos,
        prazos_entrega=prazos,
        riscos=riscos,
        max_bid_value=notice.estimated_value,
        market_estimate=resolved_market,
        estimated_margin_pct=margin,
        margin_note=note,
        ok=True,
    )


def compute_margin_pct(
    max_bid_value: Decimal | None,
    market_estimate: Decimal | None,
) -> Decimal | None:
    """Margem Bruta % = ((Valor Total Edital − Custo Total) / Valor Total Edital) × 100.

    `market_estimate` deve ser o Custo Total (= Σ Quantidade × Preço Unitário).
    """
    if max_bid_value is None or market_estimate is None:
        return None
    if max_bid_value <= 0:
        return None
    raw = (max_bid_value - market_estimate) / max_bid_value * Decimal("100")
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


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


def _extract_json(text: str) -> dict | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    candidates = [cleaned]
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL | re.IGNORECASE)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())
    match = _JSON_BLOCK.search(cleaned)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def _as_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _default_margin_note(
    max_bid: Decimal | None,
    market: Decimal | None,
    margin: Decimal | None,
) -> str:
    if max_bid is None:
        return "Valor máximo do edital ausente; margem não calculada."
    if market is None:
        return "Estimativa de mercado ausente; margem não calculada."
    if margin is None:
        return "Não foi possível calcular a margem com os valores disponíveis."
    return (
        f"Margem estimada de {margin}% "
        f"(edital R$ {max_bid:.2f} vs mercado R$ {market:.2f})."
    )


def _clip(text: str, limit: int = _OBJECT_LIMIT) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned or "não informado"
    return cleaned[: limit - 1] + "…"
