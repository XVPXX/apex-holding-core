"""Motor de arbitragem item-a-item — nunca compara lote total a custo de um SKU.

Margem bruta por item::

    Margem = ((Valor_Estimado_Item - Custo_Mercado_Item) / Valor_Estimado_Item) * 100

Para lotes multi-item (ex.: equipamento fotográfico + SSD), isola o valor
estimado de cada linha **antes** do lookup de mercado e só então calcula a margem.

Quando o catálogo/fornecedores não devolvem cotação unitária, aplica-se o
**fallback inteligente de margem**: custo = 70% do valor estimado da linha
(margem preliminar ~30%), sinalizado como
``[Custo Estimado por Proporção de Mercado]``.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.filters import fold_text
from src.modules.bidding.market_pricing import (
    ProductAttributes,
    StoreSearchLink,
    default_target_margin_pct,
    extract_product_attributes,
    product_search_query,
    resolve_market_quote,
    suggested_bid_from_cogs,
    unit_cost_for_family,
)
from src.modules.bidding.pncp_client import BiddingNotice, PncpLotItem

LOGGER = logging.getLogger("src.modules.bidding.arbitrage_engine")

ViabilityCode = Literal["alta", "media", "risco", "cotacao"]
CostBasis = Literal["market", "proportional", "supplier", "none"]
ObjectNature = Literal["goods", "concession", "rental", "license", "intangible_service"]

# Concessão / locação / permissão / intangíveis — sem COGS de mercadoria.
# Hints já em forma folded (sem acento) para casar com fold_text().
_CONCESSION_HINTS = (
    "concessao onerosa",
    "concessao de uso",
    "concessao de espaco",
    "concessao de espaco publico",
    "concessao de espaco fisico",
    "permissao de uso",
    "cessao de uso",
    "exploracao comercial",
    "espaco para cafeteria",
    "espaco fisico",
    "espaco comercial",
    "cantina",
    "lanchonete",
    "cafeteria",
    "box comercial",
    "ponto comercial",
    "metros quadrados",
    "metro quadrado",
    "area construida",
    "imovel comercial",
)
_RENTAL_HINTS = (
    "locacao de imovel",
    "locacao de espaco",
    "locacao de sala",
    "aluguel de imovel",
    "aluguel de espaco",
    "arrendamento",
    "locacao onerosa",
)

# Banner canônico no Resumo do Lote (concessão / imóvel / permissão).
CONCESSION_NO_COGS_BANNER = (
    "Contrato de Concessão / Imóvel — Sem Custos de Insumos de Revenda. "
    "Analisar viabilidade contratual via Auditoria Grok."
)
_LICENSE_HINTS = (
    "licenca de uso de software",
    "licenciamento de software",
    "assinatura de software",
    "saas",
    "software as a service",
)
_INTANGIBLE_HINTS = (
    "credenciamento",
    "chamamento publico",
    "permissionario",
    "outorga",
)

VIABILITY_HIGH_PCT = Decimal("20")
VIABILITY_MEDIUM_PCT = Decimal("10")
VIABILITY_LABELS: dict[ViabilityCode, str] = {
    "alta": "Margem Alta",
    "media": "Média",
    "risco": "Risco",
}

# Fallback: custo base = 70% do valor do órgão → margem preliminar ~30%.
PROPORTIONAL_COST_RATIO = Decimal("0.70")
PROPORTIONAL_COST_LABEL = "[Custo Estimado por Proporção de Mercado]"

_WS = re.compile(r"\s+")
# Quantidade + produto (com cauda de atributos até separador).
_QTY_PRODUCT = re.compile(
    r"(?P<qty>\d{1,5})\s*"
    r"(?P<body>"
    r"(?:all[-\s]?in[-\s]?ones?|notebooks?|computadores?|desktops?|"
    r"nobreaks?|no[-\s]?breaks?|impressoras?(?:\s+multifuncionais?)?|"
    r"monitores?|servidores?|workstations?|estações?\s+de\s+trabalho|"
    r"discos?\s+r[ií]gidos?|hard\s+disks?|hds?|ssds?|"
    r"equipamentos?\s+fotogr[aá]ficos?|c[aâ]meras?\s+fotogr[aá]ficas?|"
    r"licenças?(?:\s+de\s+software)?|equipamentos?(?:\s+de\s+ti)?)"
    r"(?:[^,;/\n]*?)"
    r")"
    r"(?=(?:\s*(?:,|;|/|\be\b|\bcom\b|\bpara\b)|$))",
    re.IGNORECASE,
)
# Valor estimado explícito perto do item: "SSD ... R$ 520,00" ou "valor 520.00"
_NEAR_VALUE = re.compile(
    r"(?:r\$\s*|valor(?:\s+estimado)?(?:\s+unit[aá]rio)?(?:\s+de)?\s*)"
    r"(?P<val>\d{1,3}(?:\.\d{3})*(?:,\d{2})|\d+(?:[.,]\d{2})?)",
    re.IGNORECASE,
)
# Produto sem quantidade explícita (assume 1).
_BARE_PRODUCT = re.compile(
    r"\b(?P<body>"
    r"(?:ssds?|hds?|discos?\s+r[ií]gidos?|hard\s+disks?|"
    r"notebooks?|computadores?|desktops?|all[-\s]?in[-\s]?ones?|"
    r"nobreaks?|no[-\s]?breaks?|impressoras?(?:\s+multifuncionais?)?|"
    r"monitores?|servidores?|workstations?|estações?\s+de\s+trabalho|"
    r"equipamentos?\s+fotogr[aá]ficos?|c[aâ]meras?\s+fotogr[aá]ficas?|"
    r"licenças?(?:\s+de\s+software)?|equipamentos?(?:\s+de\s+ti)?)"
    r"(?:\s+\d{1,4}\s*(?:tb|gb))?"
    r"(?:\s+(?:nvme|sata(?:\s*iii|\s*3)?)?)?"
    r"(?:\s+(?:m\.?\s*2|m2|2\.5|3\.5)?)?"
    r")\b",
    re.IGNORECASE,
)


class ArbitrageLineItem(BaseModel):
    """Linha isolada do lote com valor estimado próprio e custo de mercado.

    ``official_description`` is the character-faithful PNCP ``descricao`` (or the
    best parsed body when official items are unavailable). ``query_string`` is
    derived for market search only — never use it as the UI display name.
    ``product_key`` remains a short internal fold key (e.g. bolsa, camera).
    """

    model_config = ConfigDict(frozen=True)

    product_key: str
    quantity: int
    estimated_unit_value: Decimal | None = None
    estimated_line_value: Decimal | None = None
    market_unit_cost: Decimal | None = None
    market_line_cost: Decimal | None = None
    margin_pct: Decimal | None = None
    attributes: ProductAttributes | None = None
    official_description: str = ""
    query_string: str = ""
    sources: tuple[StoreSearchLink, ...] = Field(default_factory=tuple)
    note: str = ""
    item_number: int = 0
    budget_secret: bool = False
    cost_basis: CostBasis = "none"
    quantity_uncertain: bool = False
    quantity_note: str = ""


class ArbitrageResult(BaseModel):
    """Resultado do motor: margens por item + agregados do painel."""

    model_config = ConfigDict(frozen=True)

    line_items: tuple[ArbitrageLineItem, ...] = Field(default_factory=tuple)
    estimated_gross_margin_pct: Decimal | None = None
    estimated_acquisition_cost: Decimal | None = None
    max_bid_value: Decimal | None = None
    priced_estimated_total: Decimal | None = None
    viability: ViabilityCode = "risco"
    viability_label: str = VIABILITY_LABELS["risco"]
    note: str = ""
    market_sources: tuple[StoreSearchLink, ...] = Field(default_factory=tuple)
    budget_secret: bool = False
    target_margin_pct: Decimal | None = None
    suggested_bid_value: Decimal | None = None
    object_nature: ObjectNature = "goods"
    skip_goods_cogs: bool = False
    quotes_pending: bool = False
    has_proportional_estimates: bool = False
    quantity_warnings: tuple[str, ...] = Field(default_factory=tuple)


def classify_object_nature(
    object_text: str,
    *,
    modality_name: str = "",
    complementary_info: str = "",
) -> ObjectNature:
    """Classifica a natureza do objeto antes de cotar mercadorias.

    Concessão / locação / permissão / intangíveis → sem busca B2C nem COGS.
    """
    blob = fold_text(
        " ".join(
            part
            for part in (object_text or "", complementary_info or "", modality_name or "")
            if part
        )
    )
    if not blob:
        return "goods"
    if any(hint in blob for hint in _CONCESSION_HINTS):
        return "concession"
    if any(hint in blob for hint in _RENTAL_HINTS):
        return "rental"
    if any(hint in blob for hint in _LICENSE_HINTS):
        return "license"
    if any(hint in blob for hint in _INTANGIBLE_HINTS) and not any(
        token in blob
        for token in (
            "aquisicao",
            "fornecimento",
            "compra de",
            "equipamento",
            "material",
        )
    ):
        return "intangible_service"
    # Locação genérica de espaço (sem "de serviço")
    if ("locacao" in blob or "aluguel" in blob) and any(
        tok in blob for tok in ("espaco", "imovel", "sala", "area")
    ):
        return "rental"
    if "concessao" in blob or "permissao de uso" in blob:
        return "concession"
    return "goods"


def nature_skips_goods_cogs(nature: ObjectNature) -> bool:
    return nature != "goods"


def nature_viability_label(nature: ObjectNature) -> str:
    if nature in ("concession", "rental"):
        return CONCESSION_NO_COGS_BANNER
    if nature == "license":
        return "Licença / Sem COGS de mercadoria"
    if nature == "intangible_service":
        return "Serviço intangível / Sem COGS de mercadoria"
    return VIABILITY_LABELS["risco"]


def compute_item_margin_pct(
    estimated_item_value: Decimal | None,
    market_cost_item: Decimal | None,
) -> Decimal | None:
    """Margem item-a-item.

    ``Margem = ((Valor_Estimado_Item - Custo_Mercado_Item) / Valor_Estimado_Item) * 100``

    Nunca recebe o valor total do lote quando o custo é de um único SKU.
    """
    if estimated_item_value is None or market_cost_item is None:
        return None
    if estimated_item_value <= 0:
        return None
    raw = (
        (estimated_item_value - market_cost_item)
        / estimated_item_value
        * Decimal("100")
    )
    return raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def classify_viability(margin_pct: Decimal | None) -> tuple[ViabilityCode, str]:
    """Classifica a margem em Margem Alta / Média / Risco."""
    if margin_pct is None:
        return "risco", VIABILITY_LABELS["risco"]
    if margin_pct >= VIABILITY_HIGH_PCT:
        return "alta", VIABILITY_LABELS["alta"]
    if margin_pct >= VIABILITY_MEDIUM_PCT:
        return "media", VIABILITY_LABELS["media"]
    return "risco", VIABILITY_LABELS["risco"]


def proportional_market_cost(
    *,
    estimated_unit_value: Decimal | None,
    estimated_line_value: Decimal | None,
    quantity: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    """Estima custo de mercado como 70% do valor estimado do órgão.

    Preferência: total da linha; senão unitário × quantidade (mín. 1).
    Nunca deixa custo/margem vazios quando há valor estimado utilizável.
    """
    qty = quantity if quantity > 0 else Decimal("1")
    if estimated_line_value is not None and estimated_line_value > 0:
        market_line = (estimated_line_value * PROPORTIONAL_COST_RATIO).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        market_unit = (market_line / qty).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        return market_unit, market_line
    if estimated_unit_value is not None and estimated_unit_value > 0:
        market_unit = (estimated_unit_value * PROPORTIONAL_COST_RATIO).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        market_line = (market_unit * qty).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        return market_unit, market_line
    return None, None


def _line_note(
    *,
    est_line: Decimal | None,
    market_line: Decimal | None,
    cost_basis: CostBasis,
) -> str:
    if market_line is None:
        return "Sem valor estimado nem cotação — custo/margem indisponíveis."
    if cost_basis == "proportional":
        bits = [PROPORTIONAL_COST_LABEL]
        if est_line is not None:
            bits.append(
                f"Custo base = 70% de R$ {_fmt(est_line)} "
                f"(= R$ {_fmt(market_line)}); margem preliminar ~30%."
            )
        return " ".join(bits)
    if est_line is not None:
        return (
            f"Margem item = ((R$ {_fmt(est_line)} − R$ {_fmt(market_line)})"
            f" / R$ {_fmt(est_line)}) × 100"
        )
    return ""


def isolate_official_items(
    official_items: list[PncpLotItem] | tuple[PncpLotItem, ...],
    *,
    grok_client: Any | None = None,
    skip_market_quotes: bool = False,
) -> list[ArbitrageLineItem]:
    """Arbitragem a partir dos itens oficiais PNCP (qty, unitário, total).

    Cada linha usa a **descrição oficial** para cotação ampliada
    (1 oferta vencedora por SKU — nunca URL de categoria genérica).

    Com ``skip_market_quotes=True`` (pintura rápida do dossiê), pula o lookup
    de fornecedores e usa só o fallback proporcional de 70%.
    """
    lines: list[ArbitrageLineItem] = []
    for item in official_items:
        qty_dec = item.quantity if item.quantity > 0 else Decimal("1")
        # Quantidade inteira para painel; preserva fracionária no custo.
        qty = int(qty_dec) if qty_dec == qty_dec.to_integral_value() else max(1, int(qty_dec))
        body = item.description or item.short_label
        from src.modules.bidding.spec_match import (
            is_equipment_spec,
            parse_requirements,
            query_from_requirements,
        )

        requirements = parse_requirements(body)
        strict_spec = is_equipment_spec(requirements)
        spec_query = query_from_requirements(requirements) if strict_spec else ""
        quote = None
        attrs = extract_product_attributes(body)
        market_unit: Decimal | None = None
        if not skip_market_quotes:
            quote = resolve_market_quote(body, grok_client=grok_client)
            market_unit = quote.unit_price if quote else None
            if market_unit is None and attrs is not None and not strict_spec:
                market_unit = unit_cost_for_family(attrs.product_family)
            if market_unit is None and not strict_spec:
                LOGGER.info(
                    "arbitrage.market_quote_miss item=%s query=%s",
                    item.item_number,
                    (quote.query_string if quote else body)[:120],
                )
        market_line = None
        if market_unit is not None and qty_dec > 0:
            market_line = (market_unit * qty_dec).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        est_unit = item.unit_estimate
        est_line = item.line_total
        if est_line is None and est_unit is not None and qty_dec > 0:
            est_line = (est_unit * qty_dec).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        if est_unit is None and est_line is not None and qty_dec > 0:
            est_unit = (est_line / qty_dec).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        cost_basis: CostBasis = "none"
        if market_line is not None:
            cost_basis = "market"
        else:
            market_unit, market_line = proportional_market_cost(
                estimated_unit_value=est_unit,
                estimated_line_value=est_line,
                quantity=qty_dec,
            )
            if market_line is not None:
                cost_basis = "proportional"
        uncertain = bool(getattr(item, "quantity_uncertain", False))
        quantity_note = str(getattr(item, "quantity_note", "") or "")
        if uncertain:
            margin = None
        else:
            margin = compute_item_margin_pct(est_line, market_line)
        query = (
            spec_query
            or (quote.query_string if quote else "")
            or product_search_query(body)
            or item.short_label
            or body[:80]
        )
        key = fold_text(item.short_label or (attrs.product_family if attrs else query))
        note = _line_note(
            est_line=est_line, market_line=market_line, cost_basis=cost_basis
        )
        if strict_spec and quote is not None and "compat" in (quote.note or "").casefold():
            note = quote.note
        secret = bool(getattr(item, "budget_secret", False))
        if secret:
            est_unit = None
            est_line = None
            margin = None
            note = (
                "Valor unitário/total do órgão sigiloso (Lei 14.133) — "
                "COGS automático via menor cotação válida; proposta sugerida "
                "com margem padrão da plataforma."
            )
        lines.append(
            ArbitrageLineItem(
                product_key=key or f"item-{item.item_number}",
                quantity=qty,
                estimated_unit_value=est_unit,
                estimated_line_value=est_line,
                market_unit_cost=market_unit,
                market_line_cost=market_line,
                margin_pct=margin,
                attributes=attrs,
                # Display name = exact PNCP descricao (never short_label / product_key).
                official_description=item.description or "",
                query_string=query,
                sources=tuple(quote.sources if quote else ()),
                note=note,
                item_number=int(item.item_number or 0),
                budget_secret=secret,
                cost_basis=cost_basis,
                quantity_uncertain=uncertain,
                quantity_note=quantity_note,
            )
        )
    return lines


def isolate_lot_items(
    object_text: str,
    *,
    lot_estimated_value: Decimal | None = None,
    matched_terms: tuple[str, ...] = (),
    grok_client: Any | None = None,
    official_items: list[PncpLotItem] | tuple[PncpLotItem, ...] | None = None,
    skip_market_quotes: bool = False,
) -> list[ArbitrageLineItem]:
    """Isola cada item do lote com valor estimado de linha + custo de mercado.

    Preferência: itens oficiais PNCP (qty / unitário / total). Sem eles:

    1. Parse qty + atributos técnicos no objeto.
    2. Lookup de mercado **por item** (nunca lote × SKU único).
    3. Aloca valor estimado do lote entre **todos** os itens detectados
       (proporcional ao peso de mercado ou quantidade), para não inflar
       margem atribuindo o total do lote a um único SSD.
    """
    if official_items:
        return isolate_official_items(
            official_items,
            grok_client=grok_client,
            skip_market_quotes=skip_market_quotes,
        )

    text = _WS.sub(" ", (object_text or "").strip())
    drafts = _parse_item_drafts(text, matched_terms=matched_terms)
    if not drafts:
        return []

    # Cotação de mercado por rascunho
    enriched: list[dict[str, Any]] = []
    for draft in drafts:
        quote = None
        attrs = extract_product_attributes(draft["body"])
        market_unit: Decimal | None = None
        sources: tuple = ()
        query_str = attrs.query_string if attrs else draft["product_key"]
        if not skip_market_quotes:
            quote = resolve_market_quote(draft["body"], grok_client=grok_client)
            market_unit = quote.unit_price if quote else None
            if market_unit is None and attrs is not None:
                market_unit = unit_cost_for_family(attrs.product_family)
            sources = quote.sources if quote else ()
            query_str = (
                (quote.query_string if quote else None)
                or (attrs.query_string if attrs else draft["product_key"])
            )
        qty = int(draft["qty"])
        market_line = None
        if market_unit is not None and qty > 0:
            market_line = (market_unit * Decimal(qty)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        explicit = draft.get("explicit_line_value")
        enriched.append(
            {
                "product_key": draft["product_key"],
                "quantity": qty,
                "body": draft["body"],
                "attrs": attrs,
                "query": query_str,
                "sources": sources,
                "market_unit": market_unit,
                "market_line": market_line,
                "explicit_line": explicit,
                "weight": market_line
                if market_line is not None
                else Decimal(qty) * Decimal("1000"),  # peso neutro se sem preço
            }
        )

    # Valores estimados por linha
    explicit_sum = sum(
        (row["explicit_line"] for row in enriched if row["explicit_line"] is not None),
        Decimal("0"),
    )
    missing = [row for row in enriched if row["explicit_line"] is None]
    if lot_estimated_value is not None and lot_estimated_value > 0 and missing:
        remaining = lot_estimated_value - explicit_sum
        if remaining < 0:
            remaining = Decimal("0")
        weight_sum = sum((row["weight"] for row in missing), Decimal("0"))
        if weight_sum > 0:
            allocated = Decimal("0")
            for idx, row in enumerate(missing):
                if idx == len(missing) - 1:
                    share = (remaining - allocated).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                else:
                    share = (remaining * row["weight"] / weight_sum).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    allocated += share
                row["explicit_line"] = share

    # Se não há valor de lote nem explícitos: usar custo de mercado como
    # estimado (margem ~0%) — evita inflar com valor ausente.
    for row in enriched:
        if row["explicit_line"] is None and row["market_line"] is not None:
            row["explicit_line"] = row["market_line"]

    lines: list[ArbitrageLineItem] = []
    for row in enriched:
        est_line = row["explicit_line"]
        qty = row["quantity"]
        qty_dec = Decimal(qty) if qty > 0 else Decimal("1")
        est_unit = None
        if est_line is not None and qty > 0:
            est_unit = (est_line / Decimal(qty)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        market_unit = row["market_unit"]
        market_line = row["market_line"]
        cost_basis: CostBasis = "none"
        if market_line is not None:
            cost_basis = "market"
        else:
            market_unit, market_line = proportional_market_cost(
                estimated_unit_value=est_unit,
                estimated_line_value=est_line,
                quantity=qty_dec,
            )
            if market_line is not None:
                cost_basis = "proportional"
                row["market_unit"] = market_unit
                row["market_line"] = market_line
        uncertain = bool(
            qty <= 1 and est_unit is not None and est_unit >= Decimal("50000")
        )
        margin = None if uncertain else compute_item_margin_pct(est_line, market_line)
        note = _line_note(
            est_line=est_line, market_line=market_line, cost_basis=cost_basis
        )
        if uncertain:
            note = (
                "Quantidade 1 com valor unitário muito alto. "
                "A margem fica oculta até a lista oficial do PNCP confirmar a quantidade."
            )
        body_text = str(row.get("body") or "").strip()
        lines.append(
            ArbitrageLineItem(
                product_key=row["product_key"],
                quantity=qty,
                estimated_unit_value=est_unit,
                estimated_line_value=est_line,
                market_unit_cost=market_unit,
                market_line_cost=market_line,
                margin_pct=margin,
                attributes=row["attrs"],
                # Parsed object body — not PNCP oficial, but better than product_key.
                official_description=body_text,
                query_string=row["query"] or row["product_key"],
                sources=tuple(row["sources"] or ()),
                note=note,
                cost_basis=cost_basis,
                quantity_uncertain=uncertain,
                quantity_note=(
                    "quantidade 1 com valor unitário muito alto"
                    if uncertain
                    else ""
                ),
            )
        )
    return lines


def supplier_cost_basis(lines: list[ArbitrageLineItem] | tuple[ArbitrageLineItem, ...]) -> bool:
    """True só quando todo custo usado veio de cotação de fornecedor."""
    bases = {
        line.cost_basis
        for line in lines
        if line.market_line_cost is not None and line.cost_basis != "none"
    }
    return bool(bases) and bases <= {"supplier"}


def honest_viability(
    code: ViabilityCode,
    label: str,
    lines: list[ArbitrageLineItem] | tuple[ArbitrageLineItem, ...],
) -> tuple[ViabilityCode, str]:
    """Catálogo, web e proporção nunca viram Margem Alta."""
    if supplier_cost_basis(lines):
        return code, label
    bases = {line.cost_basis for line in lines if line.market_line_cost is not None}
    if not bases:
        return "cotacao", "Aguardando cotação de fornecedor"
    if bases <= {"proportional"}:
        return "cotacao", "Estimativa proporcional — informe o custo do fornecedor"
    return "cotacao", "Estimativa de catálogo — informe o custo do fornecedor"


def apply_supplier_quotes(
    lines: list[ArbitrageLineItem],
    quotes: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    tax_percent: Decimal | None = None,
    tax_regime: str | None = None,
) -> list[ArbitrageLineItem]:
    """Recalcula a linha com custo informado e frete.

    MEI: o DAS é mensal e fixo — não entra na margem deste edital.
    ME/Simples: ``tax_percent`` incide sobre o valor estimado do item.
    """
    if not quotes:
        return lines
    by_item: dict[int, dict[str, Any]] = {}
    for raw in quotes:
        if not isinstance(raw, dict):
            continue
        try:
            number = int(raw.get("item_number") or 0)
        except (TypeError, ValueError):
            number = 0
        by_item[number] = raw
    regime = (tax_regime or "").strip().lower()
    # Sem regime explícito, percentual informado continua valendo (chamadas antigas).
    apply_percent = regime in {"me", "simples", ""} and regime != "mei"
    if regime == "mei":
        apply_percent = False
    tax_pct = tax_percent if tax_percent is not None and apply_percent else Decimal("0")
    updated: list[ArbitrageLineItem] = []
    for index, line in enumerate(lines):
        quote = by_item.get(int(line.item_number or 0)) or by_item.get(index + 1)
        if quote is None or line.item_number == 0 and int(quote.get("item_number") or 0) not in (
            0,
            index + 1,
        ):
            # item_number 0 só casa se a cotação também é 0 ou a posição.
            if quote is None:
                updated.append(line)
                continue
        try:
            unit = Decimal(str(quote.get("unit_cost")))
            freight = Decimal(str(quote.get("freight") or "0"))
        except Exception:
            updated.append(line)
            continue
        qty = Decimal(line.quantity or 1)
        if qty <= 0:
            qty = Decimal("1")
        landed_line = (unit * qty + freight).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        landed_unit = (landed_line / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        est_line = line.estimated_line_value
        tax_value = Decimal("0")
        if est_line is not None and tax_pct:
            tax_value = (est_line * tax_pct / Decimal("100")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        net_cost = (landed_line + tax_value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        margin = compute_item_margin_pct(est_line, net_cost)
        supplier = str(quote.get("supplier_name") or "fornecedor").strip()
        note = (
            f"Cotação de fornecedor ({supplier}): unitário R$ {_fmt(unit)}"
            f" + frete R$ {_fmt(freight)}"
        )
        if regime == "mei":
            note += ". DAS mensal do MEI não entra nesta margem."
        elif tax_pct:
            note += f" + imposto {tax_pct}% (R$ {_fmt(tax_value)})"
        note += " Margem calculada sobre custo real informado."
        if line.quantity_uncertain:
            margin = None
            note = (
                "Cotação guardada, mas a quantidade deste item não está clara. "
                "O custo é unitário × quantidade informada + frete, e não entra na margem do lote."
            )
        updated.append(
            line.model_copy(
                update={
                    "market_unit_cost": landed_unit,
                    "market_line_cost": net_cost,
                    "margin_pct": margin,
                    "cost_basis": "supplier",
                    "note": note,
                }
            )
        )
    return updated


def evaluate_lot_arbitrage(
    notice: BiddingNotice,
    *,
    grok_client: Any | None = None,
    market_estimate_override: Decimal | None = None,
    official_items: list[PncpLotItem] | tuple[PncpLotItem, ...] | None = None,
    skip_market_quotes: bool = False,
    supplier_quotes: list[dict[str, Any]] | None = None,
    tax_percent: Decimal | None = None,
    tax_regime: str | None = None,
) -> ArbitrageResult:
    """Avalia o edital com margem item-a-item e agrega para o painel.

    CRITICAL: não compara ``notice.estimated_value`` (lote) a um único
    ``Custo_Mercado_Item``.

    Com itens oficiais PNCP, a margem ponderada do lote é::

        Margem % = ((Valor Total Edital − Custo Total de Todos os Itens)
                    / Valor Total Edital) × 100

    Sem itens oficiais, a agregada é a média ponderada das margens das
    linhas cotadas (pelo valor estimado de cada linha).

    Itens sem cotação de fornecedor recebem custo proporcional (70%) —
    nunca deixam Custo Total / Margem do Lote como vazios quando há valor.
    """
    nature = classify_object_nature(
        notice.object_text,
        modality_name=getattr(notice, "modality_name", "") or "",
        complementary_info=getattr(notice, "complementary_info", "") or "",
    )
    if nature_skips_goods_cogs(nature):
        label = nature_viability_label(nature)
        edital = notice.estimated_value
        if edital is not None and edital <= 0:
            edital = None
        return ArbitrageResult(
            line_items=(),
            estimated_gross_margin_pct=None,
            estimated_acquisition_cost=None,
            max_bid_value=edital,
            priced_estimated_total=None,
            viability="media",
            viability_label=label,
            note=(
                f"{CONCESSION_NO_COGS_BANNER} Natureza={nature}: o motor "
                "não consulta e-commerce (KaBuM/ML/Amazon) nem calcula "
                "margem de revenda de mercadorias."
            ),
            market_sources=(),
            budget_secret=bool(getattr(notice, "budget_secret", False)),
            object_nature=nature,
            skip_goods_cogs=True,
        )

    lines = isolate_lot_items(
        notice.object_text,
        lot_estimated_value=notice.estimated_value,
        matched_terms=notice.matched_terms,
        grok_client=grok_client,
        official_items=official_items,
        skip_market_quotes=skip_market_quotes,
    )
    lines = apply_supplier_quotes(
        lines,
        supplier_quotes,
        tax_percent=tax_percent,
        tax_regime=tax_regime,
    )

    priced = [
        line
        for line in lines
        if line.margin_pct is not None
        and line.estimated_line_value is not None
        and line.market_line_cost is not None
    ]
    # Custo total = Σ mercado de **todos** os itens com custo (cotado ou estimado).
    costed = [line for line in lines if line.market_line_cost is not None]
    acquisition = None
    if market_estimate_override is not None:
        acquisition = market_estimate_override.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    elif costed:
        acquisition = sum(
            (line.market_line_cost for line in costed if line.market_line_cost),
            Decimal("0"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    priced_est = None
    if priced:
        priced_est = sum(
            (line.estimated_line_value for line in priced if line.estimated_line_value),
            Decimal("0"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Valor total do edital para margem ponderada do lote.
    notice_secret = bool(getattr(notice, "budget_secret", False)) or any(
        getattr(line, "budget_secret", False) for line in lines
    )
    edital_total = None if notice_secret else notice.estimated_value
    if edital_total is not None and edital_total <= 0:
        edital_total = None
    if edital_total is None and not notice_secret:
        # Fallback: soma dos totais oficiais / estimados das linhas.
        line_sum = sum(
            (
                line.estimated_line_value
                for line in lines
                if line.estimated_line_value is not None
                and not getattr(line, "budget_secret", False)
            ),
            Decimal("0"),
        )
        if line_sum > 0:
            edital_total = line_sum.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Margem do lote só quando cada item tem cotação de fornecedor e quantidade clara.
    # Catálogo e estimativa proporcional continuam no custo da linha, sem virar %.
    lot_ready = bool(lines) and all(
        line.cost_basis == "supplier"
        and not line.quantity_uncertain
        and line.margin_pct is not None
        and line.market_line_cost is not None
        for line in lines
    )
    margin: Decimal | None = None
    used_lot_formula = False
    if lot_ready and market_estimate_override is not None and priced_est and priced_est > 0:
        margin = compute_item_margin_pct(priced_est, acquisition)
    elif lot_ready and edital_total and edital_total > 0 and acquisition is not None:
        margin = compute_item_margin_pct(edital_total, acquisition)
        used_lot_formula = True
    elif lot_ready and priced and priced_est and priced_est > 0:
        weighted = sum(
            (
                (line.margin_pct or Decimal("0")) * (line.estimated_line_value or Decimal("0"))
                for line in priced
            ),
            Decimal("0"),
        )
        margin = (weighted / priced_est).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    code, label = (
        classify_viability(margin)
        if margin is not None
        else ("cotacao", "Aguardando cotação de fornecedor")
    )
    sources = _dedupe_sources(lines)
    has_proportional = any(line.cost_basis == "proportional" for line in lines)

    note_bits: list[str] = []
    target_margin = default_target_margin_pct()
    suggested_bid: Decimal | None = None
    if notice_secret:
        # Edital sigiloso: COGS automático + margem padrão → proposta sugerida.
        suggested_bid = suggested_bid_from_cogs(
            acquisition, target_margin_pct=target_margin
        )
        if suggested_bid is not None and acquisition is not None:
            margin = target_margin
            code, label = classify_viability(margin)
            label = "Proposta sugerida"
            note_bits.append(
                "Orçamento sigiloso (Lei 14.133) — teto oculto no PNCP. "
                f"Custo estimado de aquisição R$ {_fmt(acquisition)}; "
                f"margem aplicada {target_margin}%; "
                f"proposta sugerida R$ {_fmt(suggested_bid)} "
                "(automático, sem âncora manual)."
            )
        else:
            margin = None
            code, label = "risco", "Sigiloso (Lei 14.133)"
            note_bits.append(
                "Orçamento sigiloso (Lei 14.133) — teto oculto no PNCP. "
                "Aguardando cotações válidas para calcular COGS e proposta sugerida."
            )
    elif margin is not None and used_lot_formula:
        note_bits.append("Margem do lote calculada só com as cotações de fornecedor.")
    elif margin is not None:
        note_bits.append("Margem do lote calculada com as cotações informadas.")
    elif lines and not notice_secret:
        if any(line.cost_basis == "supplier" for line in lines):
            supplier_cost = sum(
                (
                    line.market_line_cost
                    for line in lines
                    if line.cost_basis == "supplier" and line.market_line_cost
                ),
                Decimal("0"),
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if supplier_cost > 0:
                acquisition = supplier_cost
        note_bits.append(
            "A margem do lote aparece quando todos os itens têm cotação de fornecedor "
            "e a quantidade do PNCP está clara."
        )
    warnings: list[str] = []
    for line in lines:
        if not line.quantity_uncertain:
            continue
        name = (line.official_description or "item").split("\n", 1)[0][:70]
        warnings.append(
            f"Item {line.item_number or '?'}: {name} — {line.quantity_note or 'quantidade incerta'}."
        )
    if warnings:
        note_bits.append(" ".join(warnings))
    if official_items:
        note_bits.append(
            f"{len(official_items)} itens vieram da lista oficial do PNCP, com quantidade e preço unitário."
        )
    if has_proportional and not lot_ready:
        note_bits.append(
            "Itens sem cotação de fornecedor ficam de fora da margem do lote."
        )
    if skip_market_quotes:
        note_bits.append("Preços de referência ainda estão sendo atualizados.")
    if not lines:
        note_bits.append("Não foi possível separar os itens deste edital.")
    code, label = honest_viability(code, label, lines)
    if (
        not notice_secret
        and lines
        and not lot_ready
        and any(line.cost_basis == "supplier" for line in lines)
    ):
        code, label = "cotacao", "Faltam cotações de fornecedor"
    if not supplier_cost_basis(lines) and lines:
        note_bits.insert(0, f"{label}.")

    return ArbitrageResult(
        line_items=tuple(lines),
        estimated_gross_margin_pct=margin,
        estimated_acquisition_cost=acquisition,
        max_bid_value=None if notice_secret else edital_total,
        priced_estimated_total=priced_est,
        viability=code,
        viability_label=label,
        note=" ".join(note_bits).strip(),
        market_sources=sources,
        budget_secret=notice_secret,
        target_margin_pct=target_margin if notice_secret else None,
        suggested_bid_value=suggested_bid,
        object_nature=nature,
        skip_goods_cogs=False,
        quotes_pending=bool(skip_market_quotes),
        has_proportional_estimates=has_proportional,
        quantity_warnings=tuple(warnings),
    )


def _parse_item_drafts(
    text: str,
    *,
    matched_terms: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    drafts: list[dict[str, Any]] = []
    seen: set[str] = set()

    for match in _QTY_PRODUCT.finditer(text):
        qty = int(match.group("qty"))
        body = _WS.sub(" ", match.group("body").strip(" .,;"))
        if qty <= 0 or not body:
            continue
        attrs = extract_product_attributes(body)
        key = fold_text(attrs.product_family if attrs else body)
        dedupe = f"{qty}:{key}:{fold_text(body)[:48]}"
        if dedupe in seen:
            continue
        seen.add(dedupe)
        window = text[max(0, match.start() - 20) : match.end() + 48]
        explicit = _parse_near_value(window)
        drafts.append(
            {
                "qty": qty,
                "body": body,
                "product_key": key,
                "explicit_line_value": explicit,
            }
        )
        if len(drafts) >= 12:
            return drafts

    if not drafts:
        for match in _BARE_PRODUCT.finditer(text):
            body = _WS.sub(" ", match.group("body").strip(" .,;"))
            attrs = extract_product_attributes(body)
            key = fold_text(attrs.product_family if attrs else body)
            dedupe = f"1:{key}"
            if dedupe in seen:
                continue
            seen.add(dedupe)
            window = text[max(0, match.start() - 20) : match.end() + 48]
            drafts.append(
                {
                    "qty": 1,
                    "body": body,
                    "product_key": key,
                    "explicit_line_value": _parse_near_value(window),
                }
            )
            if len(drafts) >= 8:
                break

    if not drafts and matched_terms:
        for term in matched_terms:
            attrs = extract_product_attributes(term)
            if attrs is None and unit_cost_for_family(term) is None:
                continue
            key = fold_text(attrs.product_family if attrs else term)
            if key in seen:
                continue
            seen.add(key)
            drafts.append(
                {
                    "qty": 1,
                    "body": term,
                    "product_key": key,
                    "explicit_line_value": None,
                }
            )
            if len(drafts) >= 4:
                break

    return drafts


def _parse_near_value(window: str) -> Decimal | None:
    match = _NEAR_VALUE.search(window or "")
    if not match:
        return None
    raw = match.group("val").strip()
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        value = Decimal(raw)
    except Exception:  # noqa: BLE001
        return None
    if value <= 0:
        return None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _dedupe_sources(lines: list[ArbitrageLineItem]) -> tuple[StoreSearchLink, ...]:
    """Uma oferta vencedora por linha/SKU (menor preço quando houver várias)."""
    out: list[StoreSearchLink] = []
    seen_lines: set[str] = set()
    for line in lines:
        line_key = fold_text(line.query_string or line.product_key or "") or str(
            line.item_number
        )
        if line_key in seen_lines:
            continue
        winner: StoreSearchLink | None = None
        for src in line.sources:
            if winner is None:
                winner = src
                continue
            wp = winner.unit_price_estimate
            sp = src.unit_price_estimate
            if sp is not None and (wp is None or sp < wp):
                winner = src
        if winner is None:
            continue
        seen_lines.add(line_key)
        out.append(winner)
    return tuple(out)


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"
