"""Arbitragem financeira: custo de aquisição vs valor do edital e faixas de viabilidade."""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.analyzer import EditalAudit, compute_margin_pct
from src.modules.bidding.filters import fold_text
from src.modules.bidding.pncp_client import BiddingNotice

ViabilityCode = Literal["alta", "media", "risco"]
ArbitrationSource = Literal["catalog", "grok", "manual"]

# Faixas comerciais Apex Holding (margem bruta estimada).
VIABILITY_HIGH_PCT = Decimal("20")
VIABILITY_MEDIUM_PCT = Decimal("10")

VIABILITY_LABELS: dict[ViabilityCode, str] = {
    "alta": "Margem Alta",
    "media": "Média",
    "risco": "Risco",
}

# Custo unitário de referência (BRL) para catálogo TI — ordem: chave mais específica primeiro.
_UNIT_COST_BRL: tuple[tuple[str, Decimal], ...] = (
    ("all in one", Decimal("4200")),
    ("estacao de trabalho", Decimal("4800")),
    ("workstation", Decimal("5200")),
    ("notebook", Decimal("4500")),
    ("computador", Decimal("3800")),
    ("desktop", Decimal("3600")),
    ("servidor", Decimal("15000")),
    ("nobreak", Decimal("1800")),
    ("no break", Decimal("1800")),
    ("impressora multifuncional", Decimal("2800")),
    ("impressora", Decimal("2200")),
    ("monitor", Decimal("900")),
    ("disco rigido", Decimal("450")),
    ("hard disk", Decimal("450")),
    ("hd ssd", Decimal("520")),
    ("ssd", Decimal("480")),
    ("hd", Decimal("450")),
    ("licenca de software", Decimal("800")),
    ("licenca", Decimal("800")),
    ("equipamento de ti", Decimal("2500")),
    ("equipamentos de ti", Decimal("2500")),
)

# Fontes de mercado de referência (catálogo estruturado — não são URLs de compra ao vivo).
# Links apontam para vitrines/categorias públicas; preços são estimativas de catálogo Apex.
_MARKET_SOURCES: tuple[tuple[str, str, str, Decimal], ...] = (
    # product_key_substring, store_name, reference_url, unit_price_estimate
    ("notebook", "Kabum", "https://www.kabum.com.br/computadores/notebooks", Decimal("4499.00")),
    ("notebook", "Mercado Livre", "https://lista.mercadolivre.com.br/notebook", Decimal("4590.00")),
    ("notebook", "Amazon Brasil", "https://www.amazon.com.br/s?k=notebook", Decimal("4550.00")),
    ("impressora", "Kabum", "https://www.kabum.com.br/perifericos/impressoras", Decimal("2199.00")),
    ("impressora", "Mercado Livre", "https://lista.mercadolivre.com.br/impressora", Decimal("2250.00")),
    ("impressora", "Amazon Brasil", "https://www.amazon.com.br/s?k=impressora", Decimal("2220.00")),
    ("nobreak", "Kabum", "https://www.kabum.com.br/hardware/nobreaks", Decimal("1799.00")),
    ("nobreak", "Mercado Livre", "https://lista.mercadolivre.com.br/nobreak", Decimal("1850.00")),
    ("hd", "Kabum", "https://www.kabum.com.br/hardware/disco-rigido-hd", Decimal("449.00")),
    ("hd", "Mercado Livre", "https://lista.mercadolivre.com.br/hd", Decimal("459.00")),
    ("ssd", "Kabum", "https://www.kabum.com.br/hardware/ssd-2-5", Decimal("479.00")),
    ("ssd", "Amazon Brasil", "https://www.amazon.com.br/s?k=ssd", Decimal("489.00")),
    ("computador", "Kabum", "https://www.kabum.com.br/computadores", Decimal("3799.00")),
    ("computador", "Mercado Livre", "https://lista.mercadolivre.com.br/computador", Decimal("3850.00")),
    ("monitor", "Kabum", "https://www.kabum.com.br/perifericos/monitores", Decimal("899.00")),
    ("servidor", "Mercado Livre", "https://lista.mercadolivre.com.br/servidor", Decimal("14990.00")),
    ("licenca", "Amazon Brasil", "https://www.amazon.com.br/s?k=licen%C3%A7a+software", Decimal("799.00")),
    ("all in one", "Kabum", "https://www.kabum.com.br/computadores/all-in-one", Decimal("4199.00")),
)

_QTY_PRODUCT = re.compile(
    r"(?P<qty>\d{1,5})\s*"
    r"(?P<product>"
    r"all[-\s]?in[-\s]?ones?|notebooks?|computadores?|desktops?|"
    r"nobreaks?|no[-\s]?breaks?|impressoras?(?:\s+multifuncionais?)?|"
    r"monitores?|servidores?|workstations?|estações?\s+de\s+trabalho|"
    r"discos?\s+r[ií]gidos?|hard\s+disks?|hds?|ssds?|"
    r"licenças?(?:\s+de\s+software)?|equipamentos?(?:\s+de\s+ti)?"
    r")",
    re.IGNORECASE,
)
_WS = re.compile(r"\s+")


class MarketLineItem(BaseModel):
    """Item detectado no objeto: Quantidade × Preço Unitário = linha."""

    model_config = ConfigDict(frozen=True)

    product_key: str
    quantity: int
    unit_cost: Decimal
    line_total: Decimal


class MarketSourceRef(BaseModel):
    """Fonte de mercado consultada (catálogo de referência, não compra ao vivo)."""

    model_config = ConfigDict(frozen=True)

    product_key: str
    store_name: str
    unit_price_estimate: Decimal
    url: str
    note: str = "Catálogo de referência Apex — não é URL de compra ao vivo."


class MarketEstimate(BaseModel):
    """Estimativa de custo de aquisição a partir do catálogo."""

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


def classify_viability(margin_pct: Decimal | None) -> tuple[ViabilityCode, str]:
    """Classifica a margem em Margem Alta / Média / Risco."""
    if margin_pct is None:
        return "risco", VIABILITY_LABELS["risco"]
    if margin_pct >= VIABILITY_HIGH_PCT:
        return "alta", VIABILITY_LABELS["alta"]
    if margin_pct >= VIABILITY_MEDIUM_PCT:
        return "media", VIABILITY_LABELS["media"]
    return "risco", VIABILITY_LABELS["risco"]


def unit_cost_for_product(product: str) -> Decimal | None:
    """Resolve o custo unitário de catálogo para um rótulo de produto."""
    key = fold_text(_WS.sub(" ", (product or "").strip()))
    if not key:
        return None
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key in key or key in catalog_key:
            return cost
    # Singular/plural solto: "notebooks" → notebook
    singular = key.rstrip("s")
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key == singular or singular in catalog_key:
            return cost
    return None


def market_sources_for_product(product_key: str) -> list[MarketSourceRef]:
    """Lista fontes de referência (Kabum / ML / Amazon) para um produto detectado."""
    key = fold_text(_WS.sub(" ", (product_key or "").strip()))
    if not key:
        return []
    refs: list[MarketSourceRef] = []
    for catalog_key, store, url, price in _MARKET_SOURCES:
        if catalog_key in key or key in catalog_key or key.rstrip("s") == catalog_key:
            refs.append(
                MarketSourceRef(
                    product_key=key,
                    store_name=store,
                    unit_price_estimate=price,
                    url=url,
                )
            )
    return refs


def estimate_acquisition_cost(
    object_text: str,
    *,
    matched_terms: tuple[str, ...] = (),
) -> MarketEstimate:
    """Estima custo: Σ (Quantidade × Preço Unitário de Mercado) via catálogo."""
    text = _WS.sub(" ", (object_text or "").strip())
    items: list[MarketLineItem] = []
    sources: list[MarketSourceRef] = []
    seen: set[str] = set()
    seen_sources: set[str] = set()

    for match in _QTY_PRODUCT.finditer(text):
        qty = int(match.group("qty"))
        product_raw = match.group("product")
        cost = unit_cost_for_product(product_raw)
        if cost is None or qty <= 0:
            continue
        key = fold_text(product_raw)
        dedupe = f"{qty}:{key}"
        if dedupe in seen:
            continue
        seen.add(dedupe)
        line_total = (cost * Decimal(qty)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        items.append(
            MarketLineItem(
                product_key=key,
                quantity=qty,
                unit_cost=cost,
                line_total=line_total,
            )
        )
        for ref in market_sources_for_product(key):
            src_key = f"{ref.store_name}:{ref.product_key}"
            if src_key in seen_sources:
                continue
            seen_sources.add(src_key)
            sources.append(ref)
        if len(items) >= 8:
            break

    if not items and matched_terms:
        for term in matched_terms:
            cost = unit_cost_for_product(term)
            if cost is None:
                continue
            key = fold_text(term)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                MarketLineItem(
                    product_key=key,
                    quantity=1,
                    unit_cost=cost,
                    line_total=cost.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                )
            )
            for ref in market_sources_for_product(key):
                src_key = f"{ref.store_name}:{ref.product_key}"
                if src_key in seen_sources:
                    continue
                seen_sources.add(src_key)
                sources.append(ref)
            if len(items) >= 4:
                break

    if not items:
        return MarketEstimate(
            note="Não foi possível estimar custo de aquisição a partir do objeto.",
        )

    total = sum((item.line_total for item in items), Decimal("0")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return MarketEstimate(
        total_cost=total,
        line_items=tuple(items),
        sources=tuple(sources),
        note=(
            f"Custo Total = Σ (Qtd × Preço Unitário) · "
            f"{len(items)} item(ns) · R$ {total:.2f}"
        ),
    )


def build_arbitration_panel(
    notice: BiddingNotice,
    *,
    market_estimate: Decimal | None = None,
    source: ArbitrationSource | None = None,
) -> ArbitrationPanel:
    """Monta o painel: Custo Total + Margem Bruta % + fontes consultadas.

    Margem Bruta % = ((Valor Total Edital − Custo Total) / Valor Total Edital) × 100
    """
    max_bid = notice.estimated_value
    line_items: tuple[MarketLineItem, ...] = ()
    market_sources: tuple[MarketSourceRef, ...] = ()
    note = ""
    resolved_source: ArbitrationSource
    cost = market_estimate

    if cost is not None:
        resolved_source = source or "manual"
        note = "Custo de aquisição informado externamente."
        # Ainda extrai linhas/fontes do objeto para transparência no painel.
        catalog = estimate_acquisition_cost(
            notice.object_text,
            matched_terms=notice.matched_terms,
        )
        line_items = catalog.line_items
        market_sources = catalog.sources
    else:
        catalog = estimate_acquisition_cost(
            notice.object_text,
            matched_terms=notice.matched_terms,
        )
        cost = catalog.total_cost
        line_items = catalog.line_items
        market_sources = catalog.sources
        note = catalog.note
        resolved_source = "catalog"

    margin = compute_margin_pct(max_bid, cost)
    code, label = classify_viability(margin)
    if margin is not None and not note.startswith("Margem"):
        note = (
            f"Margem Bruta {margin}% = "
            f"((Edital R$ {_fmt(max_bid)} − Custo R$ {_fmt(cost)}) / Edital) × 100. "
            f"{note}"
        ).strip()

    return ArbitrationPanel(
        estimated_gross_margin_pct=margin,
        estimated_acquisition_cost=cost,
        max_bid_value=max_bid,
        viability=code,
        viability_label=label,
        source=resolved_source,
        line_items=line_items,
        market_sources=market_sources,
        note=note,
    )


def arbitration_from_audit(notice: BiddingNotice, audit: EditalAudit) -> ArbitrationPanel:
    """Integra o resultado do Grok (`audit_edital_margin`) ao painel de arbitragem."""
    cost = audit.market_estimate
    if cost is None:
        # Sem estimativa Grok — cai no catálogo.
        return build_arbitration_panel(notice)

    panel = build_arbitration_panel(
        notice,
        market_estimate=cost,
        source="grok",
    )
    note_bits = [audit.margin_note.strip()] if audit.margin_note.strip() else []
    if panel.note:
        note_bits.append(panel.note)
    return panel.model_copy(
        update={
            "note": " ".join(bit for bit in note_bits if bit).strip(),
            "estimated_gross_margin_pct": audit.estimated_margin_pct
            if audit.estimated_margin_pct is not None
            else panel.estimated_gross_margin_pct,
        }
    )


def panel_to_dict(panel: ArbitrationPanel) -> dict:
    """Serialização JSON-friendly para a API / UI."""
    return {
        "estimated_gross_margin_pct": _dec_str(panel.estimated_gross_margin_pct),
        "estimated_acquisition_cost": _dec_str(panel.estimated_acquisition_cost),
        "max_bid_value": _dec_str(panel.max_bid_value),
        "viability": panel.viability,
        "viability_label": panel.viability_label,
        "source": panel.source,
        "line_items": [
            {
                "product_key": item.product_key,
                "quantity": item.quantity,
                "unit_cost": _dec_str(item.unit_cost),
                "line_total": _dec_str(item.line_total),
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
            }
            for src in panel.market_sources
        ],
        "note": panel.note,
    }


def _dec_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value:.2f}"


def _fmt(value: Decimal | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"
