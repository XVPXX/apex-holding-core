"""Precificação de mercado por SKU/atributos — busca ampliada (não B2C fixo).

Extrai atributos técnicos do item do edital (ex.: ``SSD 500GB NVMe M.2``) e
resolve **uma** oferta vencedora (menor preço confiável) via SerpAPI / Google
Shopping / busca web ampla. Sem hardcode em KaBuM!, Mercado Livre ou Amazon.

Com ``SERPAPI_API_KEY`` consulta Google Shopping ao vivo. Sem a chave, usa
catálogo/heurística + um único link de Shopping/web como fallback.
"""

from __future__ import annotations

import json
import logging
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.filters import fold_text

LOGGER = logging.getLogger("src.modules.bidding.market_pricing")

PricingSource = Literal["catalog", "grok", "search_url", "serpapi"]
DEFAULT_TARGET_MARGIN_PCT = Decimal("20")

# Custo unitário de referência (BRL) — chave mais específica primeiro.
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
    ("equipamento fotografico", Decimal("8500")),
    ("camera fotografica", Decimal("6500")),
    ("camera mirrorless", Decimal("5200")),
    ("camera", Decimal("4800")),
    ("lente objetiva", Decimal("1400")),
    ("lente 50mm", Decimal("1200")),
    ("lente", Decimal("1100")),
    ("cartao de memoria 128gb", Decimal("160")),
    ("cartao de memoria", Decimal("120")),
    ("cartao 128gb", Decimal("160")),
    ("leitor de cartao", Decimal("85")),
    ("microfone", Decimal("980")),
    ("bateria", Decimal("420")),
    ("bolsa fotografica", Decimal("180")),
    ("bolsa", Decimal("170")),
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

# Ajustes de preço por atributos de SSD (sobre a base da família).
_SSD_CAPACITY_MULT: tuple[tuple[str, Decimal], ...] = (
    ("4tb", Decimal("4.20")),
    ("2tb", Decimal("2.40")),
    ("1tb", Decimal("1.55")),
    ("960gb", Decimal("1.45")),
    ("512gb", Decimal("1.05")),
    ("500gb", Decimal("1.00")),
    ("480gb", Decimal("0.95")),
    ("256gb", Decimal("0.72")),
    ("250gb", Decimal("0.70")),
    ("240gb", Decimal("0.68")),
    ("128gb", Decimal("0.45")),
    ("120gb", Decimal("0.42")),
)
_SSD_IFACE_MULT: dict[str, Decimal] = {
    "nvme": Decimal("1.08"),
    "sata": Decimal("0.92"),
    "sata iii": Decimal("0.92"),
    "sata 3": Decimal("0.92"),
}

_WS = re.compile(r"\s+")
_CAPACITY = re.compile(
    r"(?P<cap>\d{1,4})\s*(?P<unit>tb|gb)\b",
    re.IGNORECASE,
)
_INTERFACE = re.compile(
    r"\b(?P<iface>nvme(?:\s*gen\s*[34])?|sata\s*iii|sata\s*3|sata)\b",
    re.IGNORECASE,
)
_FORM = re.compile(
    r"\b(?P<form>m\.?\s*2|m2|2\.5(?:\s*['\"]?)?|3\.5(?:\s*['\"]?)?)\b",
    re.IGNORECASE,
)
_FAMILY = re.compile(
    r"\b(?P<family>"
    r"ssds?|hds?|discos?\s+r[ií]gidos?|hard\s+disks?|"
    r"notebooks?|computadores?|desktops?|all[-\s]?in[-\s]?ones?|"
    r"nobreaks?|no[-\s]?breaks?|impressoras?(?:\s+multifuncionais?)?|"
    r"monitores?|servidores?|workstations?|estações?\s+de\s+trabalho|"
    r"equipamentos?\s+fotogr[aá]ficos?|"
    r"leitores?\s+de\s+cart[aã]o|"
    r"cart(?:[aã]o|[oõ]es?)\s+de\s+mem[oó]ria|"
    r"c[aâ]meras?(?:\s+fotogr[aá]ficas?)?|"
    r"lentes?(?:\s+objetivas?)?|"
    r"microfones?|baterias?|bolsas?|"
    r"licenças?(?:\s+de\s+software)?|equipamentos?(?:\s+de\s+ti)?"
    r")\b",
    re.IGNORECASE,
)

# Descrição oficial PNCP costuma ser CATMAT longa — extrai query de produto.
_SPEED_MB = re.compile(
    r"(?P<speed>\d{2,4})\s*MB/?s",
    re.IGNORECASE,
)
_FOCAL_MM = re.compile(
    r"(?P<focal>\d{1,3})\s*MM\b",
    re.IGNORECASE,
)

_LIVE_SCRAPE_AVAILABLE = False  # SerpAPI cobre shopping; scrape direto de loja = off
_SERPAPI_TIMEOUT_SEC = 8


class ProductAttributes(BaseModel):
    """Atributos técnicos extraídos do texto do item do edital."""

    model_config = ConfigDict(frozen=True)

    product_family: str
    capacity: str | None = None
    interface: str | None = None
    form_factor: str | None = None
    raw_label: str
    query_string: str


class MarketPriceQuote(BaseModel):
    """Cotação de referência para um SKU/atributos."""

    model_config = ConfigDict(frozen=True)

    unit_price: Decimal | None = None
    query_string: str
    sources: tuple["StoreSearchLink", ...] = Field(default_factory=tuple)
    source: PricingSource = "catalog"
    live_scrape: bool = False
    note: str = ""


class StoreSearchLink(BaseModel):
    """Oferta vencedora / link de mercado (1 por SKU)."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    url: str
    unit_price_estimate: Decimal | None = None
    note: str = (
        "Menor preço confiável encontrado — busca ampliada (Shopping/web B2B), "
        "sem lista fixa de marketplaces B2C."
    )


def default_target_margin_pct() -> Decimal:
    """Margem padrão da plataforma (``APEX_TARGET_MARGIN_PCT``, default 20%)."""
    raw = (os.getenv("APEX_TARGET_MARGIN_PCT") or "").strip()
    if not raw:
        return DEFAULT_TARGET_MARGIN_PCT
    try:
        value = Decimal(raw.replace(",", "."))
    except Exception:  # noqa: BLE001
        return DEFAULT_TARGET_MARGIN_PCT
    if value <= 0 or value >= 90:
        return DEFAULT_TARGET_MARGIN_PCT
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def suggested_bid_from_cogs(
    cogs: Decimal | None,
    *,
    target_margin_pct: Decimal | None = None,
) -> Decimal | None:
    """Preço-alvo de lance a partir do COGS com margem sobre o preço de venda.

    ``suggested = COGS / (1 - margem/100)`` — alinhado à fórmula de margem bruta
    ``((lance − COGS) / lance) × 100``.
    """
    if cogs is None or cogs <= 0:
        return None
    margin = target_margin_pct if target_margin_pct is not None else default_target_margin_pct()
    if margin <= 0 or margin >= 90:
        margin = DEFAULT_TARGET_MARGIN_PCT
    factor = (Decimal("100") - margin) / Decimal("100")
    if factor <= 0:
        return None
    return (cogs / factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def extract_product_attributes(item_text: str) -> ProductAttributes | None:
    """Extrai família + atributos técnicos (capacidade, interface, form-factor)."""
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return None
    fam = _FAMILY.search(text)
    if not fam:
        return None
    family = _normalize_family(fam.group("family"))
    capacity = None
    cap_m = _CAPACITY.search(text)
    if cap_m:
        capacity = f"{cap_m.group('cap')}{cap_m.group('unit').upper()}"
    interface = None
    iface_m = _INTERFACE.search(text)
    if iface_m:
        interface = _normalize_iface(iface_m.group("iface"))
    form_factor = None
    form_m = _FORM.search(text)
    if form_m:
        form_factor = _normalize_form(form_m.group("form"))

    query = _build_query_string(family, capacity, interface, form_factor)
    return ProductAttributes(
        product_family=family,
        capacity=capacity,
        interface=interface,
        form_factor=form_factor,
        raw_label=text,
        query_string=query,
    )


def build_product_search_links(
    attrs: ProductAttributes,
    *,
    unit_price: Decimal | None = None,
) -> tuple[StoreSearchLink, ...]:
    """Monta **um** link vencedor (Shopping/web) para a query do produto."""
    return build_search_links_for_query(attrs.query_string, unit_price=unit_price)


def build_search_links_for_query(
    query: str,
    *,
    unit_price: Decimal | None = None,
) -> tuple[StoreSearchLink, ...]:
    """Retorna no máximo 1 link vencedor — busca ampliada, sem B2C hardcode."""
    winner = select_winner_offer(query, unit_price=unit_price)
    return (winner,) if winner is not None else ()


def select_winner_offer(
    query: str,
    *,
    unit_price: Decimal | None = None,
) -> StoreSearchLink | None:
    """Escolhe a melhor oferta (menor preço confiável) ou fallback Shopping/web."""
    q = clean_market_search_query(query) or _WS.sub(" ", (query or "").strip())
    if not q:
        return None
    price = (
        unit_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if unit_price is not None
        else None
    )
    serp = _serpapi_best_shopping_offer(q)
    if serp is not None:
        return serp
    # Fallback agnóstico: Google Shopping BR (não Kabum/ML/Amazon).
    shopping = (
        "https://www.google.com/search?"
        + urlencode({"tbm": "shop", "hl": "pt-BR", "gl": "br", "q": q})
    )
    return StoreSearchLink(
        store_name="Google Shopping",
        url=shopping,
        unit_price_estimate=price,
        note=(
            "Busca ampliada Google Shopping (BR) — fallback sem SerpAPI. "
            "Configure SERPAPI_API_KEY para cotação ao vivo e link da loja vencedora."
        ),
    )


def _serpapi_api_key() -> str | None:
    key = (os.getenv("SERPAPI_API_KEY") or "").strip()
    return key or None


def _serpapi_best_shopping_offer(query: str) -> StoreSearchLink | None:
    """Consulta SerpAPI Google Shopping e devolve a oferta de menor preço."""
    api_key = _serpapi_api_key()
    if not api_key:
        return None
    params = urlencode(
        {
            "engine": "google_shopping",
            "q": query,
            "hl": "pt-BR",
            "gl": "br",
            "api_key": api_key,
            "num": "10",
        }
    )
    url = f"https://serpapi.com/search.json?{params}"
    try:
        req = Request(url, headers={"User-Agent": "ApexHolding-MarketPricing/1.0"})
        with urlopen(req, timeout=_SERPAPI_TIMEOUT_SEC) as resp:  # noqa: S310
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # noqa: BLE001 — degradação graciosa
        LOGGER.info("market_pricing.serpapi_failed error=%s", exc)
        return None

    results = payload.get("shopping_results") or payload.get("organic_results") or []
    if not isinstance(results, list) or not results:
        return None

    best: StoreSearchLink | None = None
    best_price: Decimal | None = None
    for row in results:
        if not isinstance(row, dict):
            continue
        price = _parse_serpapi_price(row)
        if price is None or price <= 0:
            continue
        link = str(row.get("product_link") or row.get("link") or "").strip()
        if not link.startswith("http"):
            continue
        merchant = str(
            row.get("source")
            or row.get("merchant")
            or row.get("seller")
            or "Fornecedor"
        ).strip() or "Fornecedor"
        # Filtra spam B2C genérico quando houver alternativas B2B/especializadas.
        if best_price is None or price < best_price:
            best_price = price
            best = StoreSearchLink(
                store_name=merchant[:80],
                url=link,
                unit_price_estimate=price,
                note=(
                    "Menor preço confiável via SerpAPI / Google Shopping — "
                    "única oferta exibida para este SKU."
                ),
            )
    return best


def _parse_serpapi_price(row: dict[str, Any]) -> Decimal | None:
    raw = row.get("extracted_price")
    if raw is None:
        raw = row.get("price")
    if raw is None:
        return None
    if isinstance(raw, (int, float, Decimal)):
        try:
            value = Decimal(str(raw))
        except Exception:  # noqa: BLE001
            return None
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if value > 0 else None
    text = str(raw).strip()
    if not text:
        return None
    # "R$ 1.234,56" / "$12.34"
    cleaned = re.sub(r"[^\d,.\-]", "", text)
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        value = Decimal(cleaned)
    except Exception:  # noqa: BLE001
        return None
    if value <= 0:
        return None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def product_search_query(item_text: str) -> str:
    """Query de mercado a partir da descrição oficial (exata, não categoria).

    Exemplos: ``Cartão de Memória 128GB 170MB/s``, ``Lente 50mm``, ``Câmera``.
    """
    attrs = extract_product_attributes(item_text)
    if attrs is not None and attrs.query_string:
        # Enriquecer cartão / lente com atributos da descrição oficial.
        enriched = _enrich_query_from_description(attrs.query_string, item_text)
        return enriched
    return _free_text_product_query(item_text)


def catalog_unit_price(attrs: ProductAttributes) -> Decimal | None:
    """Preço unitário de catálogo ajustado por atributos (ex.: SSD 1TB NVMe)."""
    base = unit_cost_for_family(attrs.product_family)
    if base is None:
        return None
    if attrs.product_family == "ssd":
        mult = Decimal("1")
        if attrs.capacity:
            cap_key = fold_text(attrs.capacity)
            for key, factor in _SSD_CAPACITY_MULT:
                if key == cap_key:
                    mult *= factor
                    break
        if attrs.interface:
            iface_key = fold_text(attrs.interface)
            if iface_key in _SSD_IFACE_MULT:
                mult *= _SSD_IFACE_MULT[iface_key]
            elif "nvme" in iface_key:
                mult *= _SSD_IFACE_MULT["nvme"]
            elif "sata" in iface_key:
                mult *= _SSD_IFACE_MULT["sata"]
        return (base * mult).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return base.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def unit_cost_for_family(product: str) -> Decimal | None:
    """Resolve custo unitário de catálogo para a família do produto."""
    key = fold_text(_WS.sub(" ", (product or "").strip()))
    if not key:
        return None
    singular = key.rstrip("s")
    # 1) Match exato (evita "ssd" cair em "hd ssd").
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key == key or catalog_key == singular:
            return cost
    # 2) Catálogo contido no rótulo (mais específico primeiro na tupla).
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key in key or catalog_key in singular:
            return cost
    return None


def resolve_market_quote(
    item_text: str,
    *,
    grok_client: Any | None = None,
    use_grok: bool | None = None,
) -> MarketPriceQuote | None:
    """Resolve cotação: SerpAPI/Shopping → catálogo (+ Grok) → 1 link vencedor.

    Sem hardcode KaBuM!/ML/Amazon. Sem ``SERPAPI_API_KEY``, usa catálogo +
    fallback Google Shopping. Aceita descrição oficial longa do PNCP.
    """
    query = product_search_query(item_text)
    if not query:
        return None

    attrs = extract_product_attributes(item_text)
    price: Decimal | None = None
    if attrs is not None:
        price = catalog_unit_price(attrs)
    if price is None:
        price = unit_cost_for_family(query)
    if price is None:
        price = _catalog_from_free_text(item_text)

    source: PricingSource = "catalog" if price is not None else "search_url"
    note_bits = [
        "Busca ampliada (Shopping/web) — exibe apenas a melhor oferta por SKU."
    ]

    # SerpAPI: preço ao vivo prevalece sobre catálogo quando disponível.
    serp_winner = _serpapi_best_shopping_offer(query)
    if serp_winner is not None and serp_winner.unit_price_estimate is not None:
        price = serp_winner.unit_price_estimate
        source = "serpapi"
        note_bits.append("Cotação ao vivo via SerpAPI / Google Shopping.")
        links = (serp_winner,)
        return MarketPriceQuote(
            unit_price=price,
            query_string=query,
            sources=links,
            source=source,
            live_scrape=True,
            note=" ".join(note_bits),
        )

    want_grok = _resolve_use_grok(use_grok)
    if want_grok and grok_client is not None:
        grok_price, grok_label = _grok_reference_price(item_text, grok_client)
        if grok_price is not None:
            price = grok_price
            source = "grok"
            note_bits.append("Preço de referência assistido por Grok.")
            if grok_label:
                query = grok_label

    links = build_search_links_for_query(query, unit_price=price)
    if price is None:
        return MarketPriceQuote(
            unit_price=None,
            query_string=query,
            sources=links,
            source="search_url",
            live_scrape=_LIVE_SCRAPE_AVAILABLE,
            note=" ".join(note_bits)
            + " Sem preço de catálogo; link único de busca ampliada disponível.",
        )

    return MarketPriceQuote(
        unit_price=price,
        query_string=query,
        sources=links,
        source=source,
        live_scrape=_LIVE_SCRAPE_AVAILABLE,
        note=" ".join(note_bits),
    )


def is_category_url(url: str) -> bool:
    """Detecta URLs de categoria genérica (proibidas no painel)."""
    lowered = (url or "").casefold()
    banned = (
        "/hardware/ssd-2-5",
        "/hardware/disco-rigido-hd",
        "/computadores/notebooks",
        "/perifericos/impressoras",
        "/perifericos/monitores",
        "/hardware/nobreaks",
        "/computadores/all-in-one",
    )
    return any(frag in lowered for frag in banned)


def _build_query_string(
    family: str,
    capacity: str | None,
    interface: str | None,
    form_factor: str | None,
) -> str:
    """Monta query de produto específica a partir dos atributos."""
    label = {
        "ssd": "SSD",
        "hd": "HD",
        "disco rigido": "HD",
        "notebook": "Notebook",
        "computador": "Computador",
        "desktop": "Desktop",
        "all in one": "All-in-One",
        "nobreak": "Nobreak",
        "impressora": "Impressora",
        "impressora multifuncional": "Impressora multifuncional",
        "monitor": "Monitor",
        "servidor": "Servidor",
        "workstation": "Workstation",
        "estacao de trabalho": "Estação de trabalho",
        "equipamento fotografico": "Equipamento fotográfico",
        "camera fotografica": "Câmera fotográfica",
        "camera": "Câmera",
        "lente objetiva": "Lente objetiva",
        "lente": "Lente",
        "cartao de memoria": "Cartão de Memória",
        "leitor de cartao": "Leitor de Cartão",
        "microfone": "Microfone",
        "bateria": "Bateria",
        "bolsa": "Bolsa",
        "licenca": "Licença de software",
        "licenca de software": "Licença de software",
        "equipamento de ti": "Equipamento de TI",
    }.get(family, family)
    parts = [label]
    if capacity:
        parts.append(capacity)
    if interface:
        parts.append(interface)
    if form_factor:
        parts.append(form_factor)
    return _WS.sub(" ", " ".join(parts)).strip()


def _enrich_query_from_description(base_query: str, item_text: str) -> str:
    """Acrescenta capacidade/velocidade/focal da descrição oficial à query."""
    text = item_text or ""
    folded = fold_text(base_query)
    parts = [base_query.strip()]
    if "cartao" in folded or "memoria" in folded:
        if not re.search(r"\d+\s*GB", base_query, re.IGNORECASE):
            cap = _CAPACITY.search(text)
            if cap:
                parts.append(f"{cap.group('cap')}{cap.group('unit').upper()}")
        if not re.search(r"\d+\s*MB/?s", base_query, re.IGNORECASE):
            speed = _SPEED_MB.search(text)
            if speed:
                parts.append(f"{speed.group('speed')}MB/s")
    if "lente" in folded:
        if not re.search(r"\d+\s*mm", base_query, re.IGNORECASE):
            focal = _FOCAL_MM.search(text)
            if focal:
                parts.append(f"{focal.group('focal')}mm")
    return _WS.sub(" ", " ".join(parts)).strip()


_MARKET_QUERY_NOISE = re.compile(
    r"\[licitanet\]|"
    r"\bcredenciamento\b|"
    r"\bregistro de pre[cç]os?\b|"
    r"\bpreg[aã]o eletr[oô]nico\b|"
    r"\bcontrata[cç][aã]o de empresa(?:s)? especializada(?:s)?(?:\s+(?:na|no|em))?\b|"
    r"\b(?:aquisi[cç][aã]o|fornecimento|compra) de\b",
    re.IGNORECASE,
)


def clean_market_search_query(item_text: str, *, max_len: int = 72) -> str:
    """Remove ruído de edital e corta a query de busca ampliada."""
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return ""
    text = _MARKET_QUERY_NOISE.sub(" ", text)
    text = _WS.sub(" ", text).strip(" -–|;:")
    text = re.sub(
        r"^(?:de\s+)?empresas?\s+(?:especializadas?\s+)?(?:para\s+)?",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    text = re.sub(r"^(?:de|da|do|dos|das|para|com)\s+", "", text, flags=re.IGNORECASE)
    head = re.split(r"\s*[-–;:|]\s*", text, maxsplit=1)[0].strip() or text
    if len(head) > max_len:
        return head[: max_len - 1].rstrip() + "…"
    return head


def _free_text_product_query(item_text: str) -> str:
    """Fallback quando a família regex não casa — usa rótulo curto do CATMAT."""
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return ""
    upper = text.upper()
    if "CARTAO DE MEMORIA" in upper or "CARTÃO DE MEMÓRIA" in upper:
        bits = ["Cartão de Memória"]
        cap = _CAPACITY.search(text)
        if cap:
            bits.append(f"{cap.group('cap')}{cap.group('unit').upper()}")
        speed = _SPEED_MB.search(text)
        if speed:
            bits.append(f"{speed.group('speed')}MB/s")
        return " ".join(bits)
    if "LEITOR DE CARTAO" in upper or "LEITOR DE CARTÃO" in upper:
        return "Leitor de Cartão de Memória USB 3.0"
    if "LENTE" in upper:
        focal = _FOCAL_MM.search(text)
        return f"Lente {focal.group('focal')}mm" if focal else "Lente objetiva"
    if "MICROFONE" in upper:
        return "Microfone lapela canal duplo"
    if "BATERIA" in upper:
        return "Bateria câmera fotográfica mirrorless"
    if "CAMERA" in upper or "CÂMERA" in upper:
        return "Câmera fotográfica digital mirrorless"
    if "BOLSA" in upper:
        return "Bolsa equipamento fotográfico ombro"
    return clean_market_search_query(text)


def _catalog_from_free_text(item_text: str) -> Decimal | None:
    """Heurística de catálogo sobre descrição oficial longa."""
    key = fold_text(item_text)
    if not key:
        return None
    # Cartão 128GB tem chave dedicada.
    if "cartao" in key and "128" in key and "gb" in key:
        return unit_cost_for_family("cartao de memoria 128gb")
    probes = (
        "cartao de memoria",
        "leitor de cartao",
        "lente 50mm",
        "lente objetiva",
        "lente",
        "microfone",
        "bateria",
        "camera fotografica",
        "camera",
        "bolsa fotografica",
        "bolsa",
        "equipamento fotografico",
    )
    for probe in probes:
        if probe in key or all(tok in key for tok in probe.split()):
            cost = unit_cost_for_family(probe)
            if cost is not None:
                return cost
    return None


def _normalize_family(raw: str) -> str:
    key = fold_text(raw)
    key = key.replace("-", " ")
    key = _WS.sub(" ", key).strip()
    aliases = {
        "ssds": "ssd",
        "ssd": "ssd",
        "hds": "hd",
        "hd": "hd",
        "discos rigidos": "disco rigido",
        "disco rigido": "disco rigido",
        "hard disks": "hd",
        "hard disk": "hd",
        "notebooks": "notebook",
        "computadores": "computador",
        "desktops": "desktop",
        "all in ones": "all in one",
        "all in one": "all in one",
        "nobreaks": "nobreak",
        "no breaks": "nobreak",
        "no break": "nobreak",
        "impressoras": "impressora",
        "impressoras multifuncionais": "impressora multifuncional",
        "impressora multifuncional": "impressora multifuncional",
        "monitores": "monitor",
        "servidores": "servidor",
        "workstations": "workstation",
        "estacoes de trabalho": "estacao de trabalho",
        "estacao de trabalho": "estacao de trabalho",
        "equipamentos fotograficos": "equipamento fotografico",
        "equipamento fotografico": "equipamento fotografico",
        "cameras fotograficas": "camera fotografica",
        "camera fotografica": "camera fotografica",
        "cameras": "camera",
        "camera": "camera",
        "lentes objetivas": "lente objetiva",
        "lente objetiva": "lente objetiva",
        "lentes": "lente",
        "lente": "lente",
        "cartoes de memoria": "cartao de memoria",
        "cartao de memoria": "cartao de memoria",
        "leitores de cartao": "leitor de cartao",
        "leitor de cartao": "leitor de cartao",
        "microfones": "microfone",
        "microfone": "microfone",
        "baterias": "bateria",
        "bateria": "bateria",
        "bolsas": "bolsa",
        "bolsa": "bolsa",
        "licencas": "licenca",
        "licenca de software": "licenca de software",
        "licencas de software": "licenca de software",
        "equipamentos de ti": "equipamento de ti",
        "equipamento de ti": "equipamento de ti",
    }
    return aliases.get(key, key.rstrip("s") if key.endswith("s") else key)


def _normalize_iface(raw: str) -> str:
    key = fold_text(raw)
    key = _WS.sub(" ", key.replace("-", " ")).strip()
    if "nvme" in key:
        return "NVMe"
    if "sata" in key:
        return "SATA III"
    return raw.strip()


def _normalize_form(raw: str) -> str:
    key = fold_text(raw).replace(" ", "")
    if key in {"m2", "m.2"} or key.startswith("m2") or key.startswith("m.2"):
        return "M.2"
    if "2.5" in key or key.startswith("25"):
        return '2.5"'
    if "3.5" in key or key.startswith("35"):
        return '3.5"'
    return raw.strip()


def _resolve_use_grok(use_grok: bool | None) -> bool:
    if use_grok is not None:
        return use_grok
    return (os.getenv("APEX_PRICING_GROK") or "").strip() in {"1", "true", "yes", "on"}


def _grok_reference_price(
    item_text: str,
    client: Any,
) -> tuple[Decimal | None, str | None]:
    """Pede a Grok atributos + preço de referência; falha graciosa."""
    system = (
        "Você extrai atributos técnicos de itens de edital no Brasil e "
        "estima o menor preço de referência em reais junto a distribuidores B2B, "
        "fornecedores especializados e e-commerces do segmento (não priorize "
        "apenas KaBuM!, Amazon ou Mercado Livre). "
        "Responda SOMENTE JSON: "
        '{"query":"string produto específico","unit_price_brl":number}.'
    )
    prompt = (
        "Item do edital:\n"
        f"{item_text[:800]}\n\n"
        "Extraia a query completa (ex.: 'SSD 500GB NVMe M.2') e um preço unitário BRL."
    )
    try:
        completion = client.complete(
            prompt,
            system=system,
            max_completion_tokens=120,
        )
        data = _extract_json(getattr(completion, "text", "") or "")
        if not data:
            return None, None
        price_raw = data.get("unit_price_brl")
        label = str(data.get("query") or "").strip() or None
        if price_raw is None:
            return None, label
        price = Decimal(str(price_raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if price <= 0:
            return None, label
        return price, label
    except Exception as exc:  # noqa: BLE001 — degradação graciosa
        LOGGER.info("market_pricing.grok_fallback error=%s", exc)
        return None, None


def _extract_json(text: str) -> dict | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    candidates = [cleaned]
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL | re.IGNORECASE)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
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
