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
    "Você é o analista de editais da Apex Holding (multisector: TI, obras, saúde, "
    "veículos, serviços, locação). "
    "Responda SOMENTE com JSON válido (sem markdown), em português. "
    "Quando o prompt incluir texto do Termo de Referência / Edital em PDF, "
    "EXTRAIA obrigatoriamente desse PDF: prazo de entrega exato, local de execução "
    "e endereço de entrega, condições de pagamento, exigências técnicas de "
    "garantia/amostra. Com PDF analisado, NUNCA responda "
    "'não informado no edital' para esses campos — cite o trecho encontrado. "
    "Só use 'não informado no edital' se o PDF realmente não trouxer o dado "
    "após busca explícita. "
    "Sem PDF, não invente exigências ou prazos; use 'não informado no edital' "
    "quando faltar dado. Extraia quantidades unitárias do objeto "
    "(ex.: 10 impressoras, 5 HDs). "
    "Mapeie: Condições de Pagamento, Prazos de Entrega, Local de Execução, "
    "Exigências Técnicas e Riscos Ocultos. "
    "Para market_estimate_brl, calcule Custo Total = Σ (Quantidade × Preço Unitário de Mercado) "
    "em BRL; se for impossível, use null. "
    "Margem Bruta % = ((Valor Total Edital − Custo Total) / Valor Total Edital) × 100. "
    "Inclua risk_alerts (lista de alertas acionáveis), price_suggestion_brl (lance sugerido "
    "conservador ou null) e viability (alta|media|baixa|risco). "
    "Se o objeto for locação/concessão de espaço físico, marque viability=risco e "
    "avise que não há cotação de mercadoria (sem COGS de revenda)."
)
AUDIT_MAX_TOKENS = 1600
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
    condicoes_pagamento: str = ""
    local_execucao: str = ""
    max_bid_value: Decimal | None = None
    market_estimate: Decimal | None = None
    estimated_margin_pct: Decimal | None = None
    margin_note: str = ""
    risk_alerts: list[str] = []
    price_suggestion_brl: Decimal | None = None
    viability: str = ""
    local_margin_pct: Decimal | None = None
    grok_margin_pct: Decimal | None = None
    model: str = ""
    completion_id: str = ""
    raw_text: str = ""
    ok: bool = True
    error: str | None = None
    pdf_analyzed: bool = False
    pdf_attachment_title: str = ""
    pdf_char_count: int = 0
    pdf_error: str | None = None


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
    local_margin_pct: Decimal | None = None,
    local_cost: Decimal | None = None,
    arbitration_summary: str = "",
    pdf_text: str = "",
    pdf_attachment_title: str = "",
    pdf_analyzed: bool = False,
    pdf_error: str | None = None,
) -> EditalAudit:
    """Resume o edital em 3 pontos e calcula margem (valor máximo vs mercado).

    Quando `local_margin_pct` / `local_cost` (arbitrage_engine) são fornecidos,
    o prompt envia esses âncoras ao Grok e o resultado é mesclado: margem local
    prevalece se numérica; Grok enriquece risk_alerts / price_suggestion / viability.

    Com ``pdf_text`` (TR/Edital), o Grok deve extrair prazos, local e pagamento
    do PDF — sem responder «não informado» se o trecho existir.
    """
    prompt_market = market_estimate if market_estimate is not None else local_cost
    has_pdf = bool(pdf_analyzed and (pdf_text or "").strip())
    try:
        completion = xai_client.complete(
            build_audit_prompt(
                notice,
                market_estimate=prompt_market,
                local_margin_pct=local_margin_pct,
                arbitration_summary=arbitration_summary,
                pdf_text=pdf_text if has_pdf else "",
                pdf_attachment_title=pdf_attachment_title if has_pdf else "",
            ),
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
            market_estimate=market_estimate if market_estimate is not None else local_cost,
            local_margin_pct=local_margin_pct,
            ok=False,
            error=str(exc),
            pdf_analyzed=has_pdf,
            pdf_attachment_title=pdf_attachment_title or "",
            pdf_char_count=len(pdf_text or "") if has_pdf else 0,
            pdf_error=pdf_error,
        )

    # market_estimate arg = only user-provided; Grok JSON may fill market_estimate_brl.
    parsed = parse_audit_response(
        completion.text,
        notice=notice,
        market_estimate=market_estimate,
        local_margin_pct=local_margin_pct,
        pdf_analyzed=has_pdf,
    )
    return parsed.model_copy(
        update={
            "model": completion.model,
            "completion_id": completion.id,
            "raw_text": completion.text.strip(),
            "pdf_analyzed": has_pdf,
            "pdf_attachment_title": pdf_attachment_title or "",
            "pdf_char_count": len(pdf_text or "") if has_pdf else 0,
            "pdf_error": None if has_pdf else pdf_error,
        }
    )


def merge_audit_with_local(
    audit: EditalAudit,
    *,
    local_margin_pct: Decimal | None = None,
    local_cost: Decimal | None = None,
    local_viability: str = "",
) -> EditalAudit:
    """Mescla regras locais de margem com o JSON estruturado do Grok."""
    updates: dict = {}
    if local_cost is not None and audit.market_estimate is None:
        updates["market_estimate"] = local_cost
    grok_margin = audit.estimated_margin_pct
    if local_margin_pct is not None:
        updates["local_margin_pct"] = local_margin_pct
        updates["estimated_margin_pct"] = local_margin_pct
        if grok_margin is not None:
            updates["grok_margin_pct"] = grok_margin
        note = audit.margin_note or ""
        local_note = (
            f"Margem local (arbitrage_engine) {local_margin_pct}% "
            f"prevalece sobre Grok"
            + (f" ({grok_margin}%)." if grok_margin is not None else ".")
        )
        updates["margin_note"] = f"{note} {local_note}".strip() if note else local_note
    elif local_margin_pct is None and grok_margin is not None:
        updates["grok_margin_pct"] = grok_margin
    if not (audit.viability or "").strip() and local_viability:
        updates["viability"] = _normalize_viability(local_viability)
    if updates:
        return audit.model_copy(update=updates)
    return audit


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
    local_margin_pct: Decimal | None = None,
    arbitration_summary: str = "",
    pdf_text: str = "",
    pdf_attachment_title: str = "",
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
    local_line = (
        f"{local_margin_pct:.2f}%"
        if local_margin_pct is not None
        else "não calculada localmente"
    )
    has_pdf = bool((pdf_text or "").strip())
    lines = [
        "Audite o edital abaixo e devolva JSON com exatamente estas chaves:",
        "{",
        '  "requisitos_tecnicos": "string",',
        '  "prazos_entrega": "string",',
        '  "riscos": "string",',
        '  "condicoes_pagamento": "string",',
        '  "local_execucao": "string",',
        '  "risk_alerts": ["string"],',
        '  "item_quantities": [{"product": "string", "quantity": number}],',
        '  "market_estimate_brl": number|null,',
        '  "price_suggestion_brl": number|null,',
        '  "viability": "alta|media|baixa|risco",',
        '  "estimated_margin_pct": number|null,',
        '  "margin_note": "string"',
        "}",
        "",
        "Campos de texto críticos: Exigências Técnicas, Prazos de Entrega, "
        "Riscos Ocultos, Condições de Pagamento e Local de Execução — objetivos e acionáveis.",
        "risk_alerts: lista curta (1–5) de alertas de risco comercial/operacional.",
        "price_suggestion_brl: lance sugerido conservador em BRL (ou null).",
        "viability: alta (≥20% margem), media (10–20%), baixa/risco (<10%).",
        "Em item_quantities, liste produtos e quantidades extraídos do objeto "
        "(ex.: impressoras=10, HDs=5). "
        "market_estimate_brl = Custo Total = Σ (Qtd × Preço Unitário). "
        "Se market_estimate_brl for fornecido pelo usuário, preserve-o; caso contrário estime.",
        "Se a margem local (arbitrage_engine) for fornecida, use-a como âncora e "
        "não invente margem conflitante sem justificar em margin_note.",
        "",
        f"Controle PNCP: {notice.control_number or 'não informado'}",
        f"Órgão: {notice.agency_name or 'não informado'} / {notice.uf or '-'}",
        f"Modalidade: {notice.modality_name or 'não informada'}",
        f"Status: {notice.status_name or 'não informado'}",
        f"Valor máximo/estimado do edital (BRL): {value}",
        f"Estimativa de mercado / custo local (BRL): {market_line}",
        f"Margem local arbitrage_engine: {local_line}",
        f"Abertura das propostas: {open_at}",
        f"Encerramento das propostas: {close_at}",
        f"Termos: {', '.join(notice.matched_terms) or 'não identificados'}",
        f"Objeto: {_clip(notice.object_text, 1200)}",
        f"Complementar: {_clip(notice.complementary_info, 600)}",
    ]
    if arbitration_summary.strip():
        lines.append(f"Resumo arbitragem local: {_clip(arbitration_summary, 800)}")
    if has_pdf:
        title = pdf_attachment_title.strip() or "Termo de Referência / Edital"
        lines.extend(
            [
                "",
                f"=== TEXTO DO PDF ANALISADO ({title}) ===",
                "Obrigatório extrair DESTE PDF: prazo de entrega exato "
                "(ex.: '10 dias úteis após empenho'), local/endereço de entrega, "
                "condições de pagamento e exigências de garantia/amostra. "
                "NÃO responda 'não informado no edital' se o dado estiver abaixo.",
                _clip(pdf_text, 24_000),
                "=== FIM DO PDF ===",
            ]
        )
    else:
        lines.append(
            "PDF do Termo de Referência NÃO disponível — baseie-se só nos "
            "metadados/objeto acima; use 'não informado no edital' se faltar dado."
        )
    return "\n".join(lines)


def parse_audit_response(
    text: str,
    *,
    notice: BiddingNotice,
    market_estimate: Decimal | None = None,
    local_margin_pct: Decimal | None = None,
    pdf_analyzed: bool = False,
) -> EditalAudit:
    """Extrai JSON do Grok e calcula margem estimada (mesclada com local se houver)."""
    data = _extract_json(text)
    if data is None:
        # Fallback: trata o texto livre como riscos e deixa os demais vazios.
        margin = local_margin_pct
        if margin is None:
            margin = compute_margin_pct(notice.estimated_value, market_estimate)
        return EditalAudit(
            control_number=notice.control_number,
            requisitos_tecnicos="não estruturado pela IA",
            prazos_entrega="não estruturado pela IA",
            riscos=(text or "").strip() or "resposta vazia do modelo",
            max_bid_value=notice.estimated_value,
            market_estimate=market_estimate,
            estimated_margin_pct=margin,
            local_margin_pct=local_margin_pct,
            margin_note="Resposta do modelo não veio em JSON; margem usa só os valores numéricos disponíveis.",
            risk_alerts=[],
            ok=True,
            pdf_analyzed=pdf_analyzed,
        )

    missing_label = (
        "não localizado no Termo de Referência (PDF)"
        if pdf_analyzed
        else "não informado no edital"
    )
    requisitos = str(data.get("requisitos_tecnicos") or "").strip() or missing_label
    prazos = str(data.get("prazos_entrega") or "").strip() or missing_label
    riscos = str(data.get("riscos") or "").strip() or missing_label
    pagamento = str(data.get("condicoes_pagamento") or "").strip() or missing_label
    local = str(data.get("local_execucao") or "").strip() or missing_label
    # Com PDF lido, rejeita o placeholder genérico se o modelo ainda o devolver.
    if pdf_analyzed:
        requisitos = _reject_empty_placeholder(requisitos, missing_label)
        prazos = _reject_empty_placeholder(prazos, missing_label)
        pagamento = _reject_empty_placeholder(pagamento, missing_label)
        local = _reject_empty_placeholder(local, missing_label)
    note = str(data.get("margin_note") or "").strip()
    alerts = _as_str_list(data.get("risk_alerts"))
    if not alerts and riscos:
        alerts = [riscos]
    price_suggestion = _as_decimal(data.get("price_suggestion_brl"))
    viability = _normalize_viability(str(data.get("viability") or ""))

    resolved_market = market_estimate
    if resolved_market is None:
        resolved_market = _as_decimal(data.get("market_estimate_brl"))

    grok_margin = _as_decimal(data.get("estimated_margin_pct"))
    if grok_margin is None:
        grok_margin = compute_margin_pct(notice.estimated_value, resolved_market)

    # Local engine wins when present; keep Grok margin separately.
    margin = local_margin_pct if local_margin_pct is not None else grok_margin
    if not note:
        note = _default_margin_note(notice.estimated_value, resolved_market, margin)

    return EditalAudit(
        control_number=notice.control_number,
        requisitos_tecnicos=requisitos,
        prazos_entrega=prazos,
        riscos=riscos,
        condicoes_pagamento=pagamento,
        local_execucao=local,
        max_bid_value=notice.estimated_value,
        market_estimate=resolved_market,
        estimated_margin_pct=margin,
        margin_note=note,
        risk_alerts=alerts,
        price_suggestion_brl=price_suggestion,
        viability=viability,
        local_margin_pct=local_margin_pct,
        grok_margin_pct=grok_margin if local_margin_pct is not None else None,
        ok=True,
        pdf_analyzed=pdf_analyzed,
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


def _as_str_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _normalize_viability(raw: str) -> str:
    folded = (raw or "").strip().casefold()
    folded = (
        folded.replace("é", "e")
        .replace("á", "a")
        .replace("ã", "a")
        .replace("í", "i")
    )
    mapping = {
        "alta": "alta",
        "high": "alta",
        "media": "media",
        "média": "media",
        "medium": "media",
        "baixa": "baixa",
        "low": "baixa",
        "risco": "risco",
        "risk": "risco",
    }
    return mapping.get(folded, folded if folded in {"alta", "media", "baixa", "risco"} else "")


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


def _reject_empty_placeholder(value: str, replacement: str) -> str:
    """Troca o placeholder genérico quando o PDF foi lido com sucesso."""
    folded = (value or "").casefold().strip()
    if folded in {
        "não informado no edital",
        "nao informado no edital",
        "não informado",
        "nao informado",
        "n/a",
        "na",
        "-",
        "—",
    }:
        return replacement
    return value


def _clip(text: str, limit: int = _OBJECT_LIMIT) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned or "não informado"
    return cleaned[: limit - 1] + "…"
