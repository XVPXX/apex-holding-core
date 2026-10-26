"""Arbitragem financeira: painel de detalhe via ``arbitrage_engine`` + ``market_pricing``.

Mantém a API pública do painel; a margem é **sempre** item-a-item::

    Margem = ((Valor_Estimado_Item - Custo_Mercado_Item) / Valor_Estimado_Item) * 100

Fontes de mercado são URLs de busca com query do produto (nunca categoria genérica).
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.analyzer import EditalAudit
from src.modules.bidding.arbitrage_engine import (
    VIABILITY_HIGH_PCT,
    VIABILITY_LABELS,
    VIABILITY_MEDIUM_PCT,
    ArbitrageLineItem,
    ArbitrageResult,
    CostBasis,
    classify_viability,
    compute_item_margin_pct,
    evaluate_lot_arbitrage,
)
from src.modules.bidding.market_pricing import (
    StoreSearchLink,
    build_product_search_links,
    extract_product_attributes,
    is_category_url,
    resolve_market_quote,
    unit_cost_for_family,
)
from src.modules.bidding.pncp_client import BiddingNotice, PncpLotItem

ViabilityCode = Literal["alta", "media", "risco"]
ArbitrationSource = Literal["catalog", "grok", "manual"]

# Re-export thresholds for auto_scanner / tests.
__all__ = [
    "VIABILITY_HIGH_PCT",
    "VIABILITY_MEDIUM_PCT",
    "VIABILITY_LABELS",
    "MarketLineItem",
    "MarketSourceRef",
    "MarketEstimate",
    "ArbitrationPanel",
    "classify_viability",
    "unit_cost_for_product",
    "market_sources_for_product",
    "estimate_acquisition_cost",
    "build_arbitration_panel",
    "arbitration_from_audit",
    "panel_to_dict",
    "compute_item_margin_pct",
    "is_category_url",
]


class MarketLineItem(BaseModel):
    """Item detectado no objeto: Quantidade × Preço Unitário = linha.

    ``official_description`` is the UI display name (PNCP ``descricao`` when
    available). ``query_string`` is only for market-search URLs.
    """

    model_config = ConfigDict(frozen=True)

    product_key: str
    quantity: int
    unit_cost: Decimal | None = None
    line_total: Decimal | None = None
    estimated_unit_value: Decimal | None = None
    estimated_line_value: Decimal | None = None
    margin_pct: Decimal | None = None
    official_description: str = ""
    query_string: str = ""
    organ_unit_estimate: Decimal | None = None
    organ_line_total: Decimal | None = None
    item_number: int = 0
    cost_basis: CostBasis = "none"
    note: str = ""


class MarketSourceRef(BaseModel):
    """Fonte de mercado: busca específica do produto (não categoria genérica)."""

    model_config = ConfigDict(frozen=True)

    product_key: str
    store_name: str
    unit_price_estimate: Decimal
    url: str
    note: str = (
        "Catálogo de referência Apex — busca estruturada por query do produto "
        "(sem scrape ao vivo; não é página de categoria genérica)."
    )


class MarketEstimate(BaseModel):
    """Estimativa de custo de aquisição a partir do catálogo / pricing."""

    model_config = ConfigDict(frozen=True)

    total_cost: Decimal | None = None
    line_items: tuple[MarketLineItem, ...] = Field(default_factory=tuple)
    sources: tuple[MarketSourceRef, ...] = Field(default_factory=tuple)
    note: str = ""


class ArbitrationPanel(BaseModel):
    """Painel de Arbitragem Financeira para a página de detalhe."""

    model_config = ConfigDict(frozen=True)

    estimated_gross_margin_pct: Decimal | None = None
    estimated_acquisition_cost: Decimal | None = None
    max_bid_value: Decimal | None = None
    viability: ViabilityCode = "risco"
    viability_label: str = VIABILITY_LABELS["risco"]
    source: ArbitrationSource = "catalog"
    line_items: tuple[MarketLineItem, ...] = Field(default_factory=tuple)
    market_sources: tuple[MarketSourceRef, ...] = Field(default_factory=tuple)
    note: str = ""
    priced_estimated_total: Decimal | None = None
    quotes_pending: bool = False
    has_proportional_estimates: bool = False


def unit_cost_for_product(product: str) -> Decimal | None:
    """Resolve o custo unitário de catálogo para um rótulo de produto."""
    attrs = extract_product_attributes(product)
    if attrs is not None:
        quote = resolve_market_quote(product)
        if quote and quote.unit_price is not None:
            return quote.unit_price
        return unit_cost_for_family(attrs.product_family)
    return unit_cost_for_family(product)


def market_sources_for_product(product_key: str) -> list[MarketSourceRef]:
    """Lista fontes de busca específica (Kabum / ML / Amazon) para um produto."""
    quote = resolve_market_quote(product_key)
    if quote is None:
        attrs = extract_product_attributes(product_key)
        if attrs is None:
            return []
        links = build_product_search_links(attrs)
        price = unit_cost_for_family(attrs.product_family) or Decimal("0")
        return [_link_to_ref(link, attrs.product_family, price) for link in links]
    price = quote.unit_price or Decimal("0")
    return [
        _link_to_ref(link, quote.query_string, price)
        for link in quote.sources
        if not is_category_url(link.url)
    ]


def estimate_acquisition_cost(
    object_text: str,
    *,
    matched_terms: tuple[str, ...] = (),
) -> MarketEstimate:
    """Estima custo via motor de arbitragem (itens isolados + pricing por SKU)."""
    from src.modules.bidding.pncp_client import BiddingNotice as _Notice

    stub = _Notice(
        control_number="ESTIMATE",
        object_text=object_text,
        matched_terms=matched_terms,
        estimated_value=None,
    )
    result = evaluate_lot_arbitrage(stub)
    return _estimate_from_result(result)


def build_arbitration_panel(
    notice: BiddingNotice,
    *,
    market_estimate: Decimal | None = None,
    source: ArbitrationSource | None = None,
    official_items: list[PncpLotItem] | tuple[PncpLotItem, ...] | None = None,
    skip_market_quotes: bool = False,
) -> ArbitrationPanel:
    """Monta o painel com margem **item-a-item** (arbitrage_engine).

    Não compara o valor total do lote ao custo de um único item de mercado.
    Com ``official_items`` (API PNCP), usa qty / unitário / total do órgão.

    ``skip_market_quotes=True`` devolve margens preliminares (70% proporcional)
    para pintura rápida; o cliente busca cotações completas em seguida.
    """
    result = evaluate_lot_arbitrage(
        notice,
        market_estimate_override=market_estimate,
        official_items=official_items,
        skip_market_quotes=skip_market_quotes,
    )
    resolved_source: ArbitrationSource
    if market_estimate is not None:
        resolved_source = source or "manual"
    else:
        resolved_source = source or "catalog"

    line_items = _lines_from_result(result)
    market_sources = _sources_from_result(result)
    note = result.note
    if market_estimate is not None and not note.startswith("Custo"):
        note = (
            f"Custo de aquisição informado externamente. {note}"
        ).strip()

    return ArbitrationPanel(
        estimated_gross_margin_pct=result.estimated_gross_margin_pct,
        estimated_acquisition_cost=result.estimated_acquisition_cost,
        max_bid_value=result.max_bid_value,
        viability=result.viability,
        viability_label=result.viability_label,
        source=resolved_source,
        line_items=line_items,
        market_sources=market_sources,
        note=note,
        priced_estimated_total=result.priced_estimated_total,
        quotes_pending=result.quotes_pending,
        has_proportional_estimates=result.has_proportional_estimates,
    )


def arbitration_from_audit(notice: BiddingNotice, audit: EditalAudit) -> ArbitrationPanel:
    """Integra o resultado do Grok (`audit_edital_margin`) ao painel de arbitragem."""
    cost = audit.market_estimate
    if cost is None:
        return build_arbitration_panel(notice)

    # Preferir motor item-a-item; override de custo só se o audit trouxer total.
    # Margem do audit (lote) é descartada se conflitar com item-a-item —
    # exceto quando o motor não isolou itens.
    panel = build_arbitration_panel(
        notice,
        market_estimate=cost,
        source="grok",
    )
    note_bits = [audit.margin_note.strip()] if audit.margin_note.strip() else []
    if panel.note:
        note_bits.append(panel.note)

    # Se o motor isolou linhas, a margem agregada item-a-item prevalece.
    # Sem linhas, cai na margem do audit (legado).
    margin = panel.estimated_gross_margin_pct
    if not panel.line_items and audit.estimated_margin_pct is not None:
        margin = audit.estimated_margin_pct
        code, label = classify_viability(margin)
        return panel.model_copy(
            update={
                "note": " ".join(bit for bit in note_bits if bit).strip(),
                "estimated_gross_margin_pct": margin,
                "viability": code,
                "viability_label": label,
            }
        )

    return panel.model_copy(
        update={
            "note": " ".join(bit for bit in note_bits if bit).strip(),
            "estimated_gross_margin_pct": margin,
        }
    )


def panel_to_dict(panel: ArbitrationPanel) -> dict:
    """Serialização JSON-friendly para a API / UI."""
    return {
        "estimated_gross_margin_pct": _dec_str(panel.estimated_gross_margin_pct),
        "estimated_acquisition_cost": _dec_str(panel.estimated_acquisition_cost),
        "max_bid_value": _dec_str(panel.max_bid_value),
        "priced_estimated_total": _dec_str(panel.priced_estimated_total),
        "viability": panel.viability,
        "viability_label": panel.viability_label,
        "source": panel.source,
        "quotes_pending": bool(panel.quotes_pending),
        "has_proportional_estimates": bool(panel.has_proportional_estimates),
        "line_items": [
            {
                "product_key": item.product_key,
                "item_number": item.item_number,
                "quantity": item.quantity,
                "unit_cost": _dec_str(item.unit_cost),
                "line_total": _dec_str(item.line_total),
                "estimated_unit_value": _dec_str(item.estimated_unit_value),
                "estimated_line_value": _dec_str(item.estimated_line_value),
                "organ_unit_estimate": _dec_str(
                    item.organ_unit_estimate
                    if item.organ_unit_estimate is not None
                    else item.estimated_unit_value
                ),
                "organ_line_total": _dec_str(
                    item.organ_line_total
                    if item.organ_line_total is not None
                    else item.estimated_line_value
                ),
                "margin_pct": _dec_str(item.margin_pct),
                "cost_basis": item.cost_basis,
                "note": item.note,
                # Display name for UI — exact PNCP descricao when from official items.
                "official_description": item.official_description
                or item.query_string
                or item.product_key,
                # Market search query only (may be shortened / enriched).
                "query_string": item.query_string,
            }
            for item in panel.line_items
        ],
        "market_sources": [
            {
                "product_key": src.product_key,
                "store_name": src.store_name,
                "unit_price_estimate": _dec_str(src.unit_price_estimate),
                "url": src.url,
                "note": src.note,
                "query_string": src.product_key,
            }
            for src in panel.market_sources
        ],
        "note": panel.note,
    }


def _estimate_from_result(result: ArbitrageResult) -> MarketEstimate:
    items = _lines_from_result(result)
    sources = _sources_from_result(result)
    if not items:
        return MarketEstimate(
            note="Não foi possível estimar custo de aquisição a partir do objeto.",
        )
    total = result.estimated_acquisition_cost
    return MarketEstimate(
        total_cost=total,
        line_items=items,
        sources=sources,
        note=(
            f"Custo Total = Σ (Qtd × Preço Unitário) item-a-item · "
            f"{len(items)} item(ns) · R$ {_fmt(total)}"
        ),
    )


def _lines_from_result(result: ArbitrageResult) -> tuple[MarketLineItem, ...]:
    """Inclui todas as linhas isoladas (mesmo sem cotação de mercado)."""
    return tuple(_arb_line_to_market(line) for line in result.line_items)


def _arb_line_to_market(line: ArbitrageLineItem) -> MarketLineItem:
    return MarketLineItem(
        product_key=line.product_key,
        quantity=line.quantity,
        unit_cost=line.market_unit_cost,
        line_total=line.market_line_cost,
        estimated_unit_value=line.estimated_unit_value,
        estimated_line_value=line.estimated_line_value,
        organ_unit_estimate=line.estimated_unit_value,
        organ_line_total=line.estimated_line_value,
        margin_pct=line.margin_pct,
        official_description=line.official_description
        or line.query_string
        or line.product_key,
        query_string=line.query_string or line.product_key,
        item_number=line.item_number,
        cost_basis=line.cost_basis,
        note=line.note,
    )


def _sources_from_result(result: ArbitrageResult) -> tuple[MarketSourceRef, ...]:
    refs: list[MarketSourceRef] = []
    seen: set[str] = set()
    for line in result.line_items:
        price = line.market_unit_cost or Decimal("0")
        key = line.query_string or line.product_key
        for src in line.sources:
            if is_category_url(src.url):
                continue
            dedupe = f"{src.store_name}:{src.url}"
            if dedupe in seen:
                continue
            seen.add(dedupe)
            refs.append(_link_to_ref(src, key, price))
    # Fallback: se linhas sem sources, gerar a partir do product_key
    if not refs:
        for line in result.line_items:
            for ref in market_sources_for_product(line.query_string or line.product_key):
                dedupe = f"{ref.store_name}:{ref.url}"
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                refs.append(ref)
    return tuple(refs)


def _link_to_ref(
    link: StoreSearchLink,
    product_key: str,
    price: Decimal,
) -> MarketSourceRef:
    unit = link.unit_price_estimate if link.unit_price_estimate is not None else price
    return MarketSourceRef(
        product_key=product_key,
        store_name=link.store_name,
        unit_price_estimate=unit.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        url=link.url,
        note=link.note,
    )


def _dec_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"
