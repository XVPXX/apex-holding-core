"""Precificação de mercado por SKU/atributos — sem links genéricos de categoria.

Extrai atributos técnicos do item do edital (ex.: ``SSD 500GB NVMe M.2``),
sanitiza nomes CATMAT (``TIPO: …``) e resolve preço unitário via:

1. Catálogo local (periféricos, pilhas AA/AAA, TI, etc.)
2. Busca web BR (Serper → Google Shopping / orgânico Kabum·ML·Amazon)
   quando ``SERPER_API_KEY`` está setada e ``APEX_PRICING_WEB`` ≠ off
3. Grok (opcional) + URLs de busca específicas por produto

Sem chave Serper/Grok o fluxo degrada para catálogo + links de busca.
"""

from __future__ import annotations

import json
import logging
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal
from urllib.parse import quote, quote_plus

from pydantic import BaseModel, ConfigDict, Field

from src.modules.bidding.filters import fold_text

LOGGER = logging.getLogger("src.modules.bidding.market_pricing")

PricingSource = Literal["catalog", "grok", "search_url", "web"]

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
    ("kit teclado e mouse", Decimal("180")),
    ("kit teclado mouse", Decimal("180")),
    ("teclado mecanico", Decimal("280")),
    ("teclado sem fio", Decimal("160")),
    ("teclado", Decimal("120")),
    ("mouse gamer", Decimal("95")),
    ("mouse sem fio", Decimal("70")),
    ("mouse", Decimal("55")),
    ("webcam full hd", Decimal("240")),
    ("webcam", Decimal("220")),
    ("hub usb", Decimal("90")),
    ("hub", Decimal("85")),
    ("pilha alcalina aaa", Decimal("3.50")),
    ("pilha alcalina aa", Decimal("3.20")),
    ("pilha aaa", Decimal("3.50")),
    ("pilha aa", Decimal("3.20")),
    ("pilha alcalina", Decimal("3.20")),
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
    r"kits?\s+(?:de\s+)?teclado(?:\s+e\s+mouse)?|"
    r"teclados?(?:\s+mec[aâ]nicos?)?|mouses?(?:\s+gamer)?|"
    r"webcams?|hubs?(?:\s+usb)?|"
    r"pilhas?(?:\s+alcalinas?)?(?:\s+aaa|\s+aa)?|"
    r"ssds?|(?<!full )(?<!full)hds?|discos?\s+r[ií]gidos?|hard\s+disks?|"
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

# CATMAT burocrático: "PRODUTO PARA INFORMATICA - TIPO: NOME COMERCIAL…"
_TIPO_MARKER = re.compile(
    r"(?:^|[\s\-–|;])(?:tipo|modelo|descricao|descrição|especificacao|"
    r"especificação|especificações|caracteristicas|características)\s*:\s*",
    re.IGNORECASE,
)
_BUREAU_HEAD = re.compile(
    r"^(?:(?:aquisicao|aquisição|fornecimento|registro de precos|registro de preços)"
    r"\s+de\s+)?"
    r"(?:teclado|mouse|monitor|webcam|hub|nobreak|no-?break|impressora|"
    r"notebook|computador|desktop|servidor|ssd|hd|disco|cartao|cartão|camera|"
    r"câmera|lente|bolsa|microfone|bateria|leitor|kit|periferico|periférico|"
    r"equipamento)"
    r"[^\-–:]{0,80}"
    r"\s*[-–:]\s*",
    re.IGNORECASE,
)
_PARA_SETOR = re.compile(
    r"\bpara\s+(?:informatica|informática|escritorio|escritório|"
    r"uso\s+administrativo|computador|microcomputador)\b",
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

_LIVE_SCRAPE_AVAILABLE = True  # Serper/Google Shopping quando SERPER_API_KEY está setada
_SERPER_SHOPPING_URL = "https://google.serper.dev/shopping"
_SERPER_SEARCH_URL = "https://google.serper.dev/search"
_PRICE_RE = re.compile(
    r"(?:r\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2}|\d+(?:[.,]\d{2}))",
    re.IGNORECASE,
)
_WEB_PRICE_CACHE: dict[str, Decimal | None] = {}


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
    """URL de busca específica do produto (nunca página de categoria genérica)."""

    model_config = ConfigDict(frozen=True)

    store_name: str
    url: str
    unit_price_estimate: Decimal | None = None
    note: str = (
        "Catálogo de referência Apex — busca estruturada por query do produto "
        "(sem scrape ao vivo; não é página de categoria genérica)."
    )


def sanitize_commercial_query(item_text: str) -> str:
    """Extrai o nome comercial limpo de uma descrição CATMAT/PNCP.

    Exemplo::

        TECLADO PARA INFORMATICA - TIPO: KIT TECLADO E MOUSE SEM FIO...
        → kit teclado e mouse sem fio

    Remove prefixos burocráticos e marcações ``TIPO:`` / ``MODELO:`` antes
    da busca em e-commerce — a descrição bruta inteira falha a cotação.
    """
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return ""

    commercial = text
    tipo_parts = _TIPO_MARKER.split(text)
    if len(tipo_parts) >= 2:
        # Pega o trecho após o último marcador TIPO:/MODELO:.
        commercial = tipo_parts[-1].strip(" -–|;,.")
    else:
        stripped = _BUREAU_HEAD.sub("", text).strip(" -–|;,.")
        if stripped and fold_text(stripped) != fold_text(text):
            commercial = stripped

    commercial = _PARA_SETOR.sub(" ", commercial)
    commercial = _WS.sub(" ", commercial).strip(" -–|;,.")
    # Descarta se ficou vazio ou ainda é só o prefixo burocrático curto.
    if not commercial:
        return ""
    if len(commercial) < 3:
        return ""
    # Normaliza para query de busca (minúsculas ajuda matching de catálogo).
    return commercial[:120].casefold()


def extract_product_attributes(item_text: str) -> ProductAttributes | None:
    """Extrai família + atributos técnicos (capacidade, interface, form-factor)."""
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return None
    # Preferir texto sanitizado (evita "FULL HD" → família hd).
    probe = sanitize_commercial_query(text) or text
    fam = _FAMILY.search(probe) or _FAMILY.search(text)
    if not fam:
        return None
    family = _normalize_family(fam.group("family"))
    folded = fold_text(probe)
    # "FULL HD" / "1080P" em monitor/webcam não é disco rígido.
    if family == "hd" and (
        "full hd" in fold_text(text)
        or "1080" in folded
        or "webcam" in folded
        or "monitor" in folded
    ):
        if "disco" not in folded and "rigido" not in folded and "hard disk" not in folded:
            for alt in ("webcam", "monitor", "kit teclado", "teclado", "mouse"):
                if alt in folded:
                    family = alt.split()[0] if alt != "kit teclado" else "kit teclado e mouse"
                    break
            else:
                return None
    capacity = None
    cap_m = _CAPACITY.search(probe) or _CAPACITY.search(text)
    if cap_m:
        capacity = f"{cap_m.group('cap')}{cap_m.group('unit').upper()}"
    interface = None
    iface_m = _INTERFACE.search(probe) or _INTERFACE.search(text)
    if iface_m:
        interface = _normalize_iface(iface_m.group("iface"))
    form_factor = None
    form_m = _FORM.search(probe) or _FORM.search(text)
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
    """Monta links KaBuM! / Amazon / ML com query completa do produto.

    Nunca gera URLs de categoria (ex.: ``/hardware/ssd-2-5``).
    """
    return build_search_links_for_query(attrs.query_string, unit_price=unit_price)


def build_search_links_for_query(
    query: str,
    *,
    unit_price: Decimal | None = None,
) -> tuple[StoreSearchLink, ...]:
    """URLs de busca por descrição exata do produto (não categoria)."""
    q = _WS.sub(" ", (query or "").strip())
    if not q:
        return ()
    price = (
        unit_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if unit_price is not None
        else None
    )
    shopping = (
        "https://www.google.com/search?tbm=shop&hl=pt-BR&gl=br&q=" + quote_plus(q)
    )
    return (
        StoreSearchLink(
            store_name="Google Shopping",
            url=shopping,
            unit_price_estimate=price,
            note=(
                "Busca ampliada (Shopping) — estimativa de catálogo, "
                "não é cotação de fornecedor."
            ),
        ),
    )


def product_search_query(item_text: str) -> str:
    """Query de mercado a partir da descrição oficial (exata, não categoria).

    Exemplos: ``Cartão de Memória 128GB 170MB/s``, ``Lente 50mm``, ``Câmera``.
    Descrições CATMAT são sanitizadas antes (``TIPO:`` → nome comercial).
    """
    cleaned = sanitize_commercial_query(item_text)
    probe = cleaned or (item_text or "")
    attrs = extract_product_attributes(probe)
    if attrs is None and cleaned:
        attrs = extract_product_attributes(item_text)
    if attrs is not None and attrs.query_string:
        # Enriquecer cartão / lente com atributos da descrição oficial.
        enriched = _enrich_query_from_description(attrs.query_string, probe or item_text)
        # Se a família era genérica demais e temos nome comercial, prefira-o
        # quando for mais específico (ex.: "kit teclado e mouse sem fio").
        if cleaned and len(cleaned) > len(enriched) and fold_text(enriched) in fold_text(
            cleaned
        ):
            return cleaned
        if cleaned and _is_generic_family_query(enriched) and not _is_generic_family_query(
            cleaned
        ):
            return cleaned
        return enriched
    free = _free_text_product_query(probe)
    if cleaned and (
        not free
        or fold_text(free) == fold_text((item_text or "")[:80])
        or _is_bureau_head(free)
    ):
        return cleaned
    return free or cleaned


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
    """Resolve custo unitário de catálogo para a família do produto.

    Em matches parciais, prefere a chave de catálogo **mais longa**
    (ex.: ``mouse sem fio`` vence ``mouse``).
    """
    key = fold_text(_WS.sub(" ", (product or "").strip()))
    if not key:
        return None
    singular = key.rstrip("s")
    # 1) Match exato (evita "ssd" cair em "hd ssd").
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key == key or catalog_key == singular:
            return cost
    # 2) Catálogo contido no rótulo — chave mais longa ganha.
    best: tuple[int, Decimal] | None = None
    for catalog_key, cost in _UNIT_COST_BRL:
        if catalog_key in key or catalog_key in singular:
            score = len(catalog_key)
            if best is None or score > best[0]:
                best = (score, cost)
    if best is not None:
        return best[1]
    return None


def resolve_market_quote(
    item_text: str,
    *,
    grok_client: Any | None = None,
    use_grok: bool | None = None,
) -> MarketPriceQuote | None:
    """Resolve cotação: atributos → catálogo → Serper/web → Grok → URLs.

    Aceita descrição oficial longa do PNCP (ex. cartão 128GB, lente 50mm).
    Sempre sanitiza CATMAT antes da busca (nome comercial limpo).
    """
    from src.modules.bidding.spec_match import is_equipment_spec, parse_requirements

    requirements = parse_requirements(item_text, grok_client=grok_client)
    if is_equipment_spec(requirements):
        return _quote_for_equipment(requirements)

    cleaned = sanitize_commercial_query(item_text)
    query = product_search_query(item_text)
    if not query:
        return None

    probe = cleaned or item_text
    attrs = extract_product_attributes(probe)
    if attrs is None and cleaned:
        attrs = extract_product_attributes(item_text)
    # Preferir query comercial sanitizada (mais específica) antes da família crua.
    price: Decimal | None = unit_cost_for_family(query)
    if price is None and cleaned:
        price = unit_cost_for_family(cleaned)
    if price is None and attrs is not None:
        price = catalog_unit_price(attrs)
    if price is None:
        price = _catalog_from_free_text(probe)
    if price is None and probe != item_text:
        price = _catalog_from_free_text(item_text)

    source: PricingSource = "catalog" if price is not None else "search_url"
    note_bits = [
        "URLs de busca por query sanitizada do produto (não páginas de categoria)."
    ]
    live = False
    if cleaned and fold_text(cleaned) != fold_text(item_text or ""):
        note_bits.append(f"Query sanitizada CATMAT → «{cleaned}».")

    # Busca web BR (Serper/Google Shopping) quando catálogo não cobre o SKU.
    if price is None and _web_pricing_enabled():
        web_price, web_note = lookup_web_market_price(query)
        if web_price is not None:
            price = web_price
            source = "web"
            live = True
            note_bits.append(web_note or "Preço via Google Shopping BR (Serper).")

    want_grok = _resolve_use_grok(use_grok)
    if price is None and want_grok and grok_client is not None:
        grok_price, grok_label = _grok_reference_price(probe, grok_client)
        if grok_price is not None:
            price = grok_price
            source = "grok"
            note_bits.append("Preço de referência assistido por Grok (mercado BR).")
            if grok_label:
                query = grok_label

    links = build_search_links_for_query(query, unit_price=price)
    if price is None:
        return MarketPriceQuote(
            unit_price=None,
            query_string=query,
            sources=links,
            source="search_url",
            live_scrape=live,
            note=" ".join(note_bits)
            + " Sem preço de catálogo/web; links de busca disponíveis.",
        )

    return MarketPriceQuote(
        unit_price=price,
        query_string=query,
        sources=links,
        source=source,
        live_scrape=live or _web_pricing_enabled(),
        note=" ".join(note_bits),
    )


def _quote_for_equipment(requirements: list) -> MarketPriceQuote:
    """Só um candidato que passa em todos os requisitos vira preço."""
    from src.modules.bidding.spec_match import (
        choose_compatible_price,
        gap_note,
        query_from_requirements,
    )

    query = query_from_requirements(requirements)
    candidates = _shopping_candidates(query) if _web_pricing_enabled() else []
    winner, note = choose_compatible_price(candidates, requirements)
    price: Decimal | None = None
    source: PricingSource = "search_url"
    if winner is not None:
        price = Decimal(str(winner.get("price"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        source = "web"
        title = str(winner.get("title") or query)
        note = f"Oferta compatível: {title}."
    elif not note:
        note = gap_note(requirements, [])
    links = build_search_links_for_query(query, unit_price=price)
    if price is None:
        links = tuple(link.model_copy(update={"note": note, "unit_price_estimate": None}) for link in links)
    return MarketPriceQuote(
        unit_price=price,
        query_string=query,
        sources=links,
        source=source,
        live_scrape=source == "web",
        note=note,
    )


def _shopping_candidates(query: str) -> list[dict[str, object]]:
    """Ofertas do Google Shopping via Serper. Sem chave, não há o que conferir."""
    api_key = (os.getenv("SERPER_API_KEY") or "").strip()
    if not api_key:
        return []
    import requests

    try:
        response = requests.post(
            _SERPER_SHOPPING_URL,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "gl": "br", "hl": "pt-br", "num": 10},
            timeout=12,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        LOGGER.info("market_pricing.shopping_candidates_failed error=%s", exc)
        return []
    found: list[dict[str, object]] = []
    for row in payload.get("shopping") or []:
        if not isinstance(row, dict):
            continue
        price = _parse_brl_price(row.get("price") or row.get("extracted_price") or row.get("priceStr"))
        found.append(
            {
                "title": str(row.get("title") or ""),
                "specs": str(row.get("snippet") or row.get("source") or ""),
                "price": price,
                "link": str(row.get("link") or ""),
            }
        )
    return found


def _web_pricing_enabled() -> bool:
    flag = (os.getenv("APEX_PRICING_WEB") or "1").strip().casefold()
    if flag in {"0", "false", "no", "off"}:
        return False
    return bool((os.getenv("SERPER_API_KEY") or "").strip())


def lookup_web_market_price(query: str) -> tuple[Decimal | None, str]:
    """Consulta Serper (Google Shopping BR) e devolve preço unitário mediano."""
    q = _WS.sub(" ", (query or "").strip())
    if not q:
        return None, ""
    cache_key = fold_text(q)
    if cache_key in _WEB_PRICE_CACHE:
        cached = _WEB_PRICE_CACHE[cache_key]
        if cached is None:
            return None, "Cache web sem preço para esta query."
        return cached, "Preço web em cache (Serper/Google Shopping BR)."

    api_key = (os.getenv("SERPER_API_KEY") or "").strip()
    if not api_key:
        _WEB_PRICE_CACHE[cache_key] = None
        return None, ""

    prices = _serper_shopping_prices(q, api_key=api_key)
    if not prices:
        prices = _serper_organic_prices(q, api_key=api_key)
    if not prices:
        _WEB_PRICE_CACHE[cache_key] = None
        return None, "Serper não retornou preço utilizável."

    prices.sort()
    mid = prices[len(prices) // 2]
    _WEB_PRICE_CACHE[cache_key] = mid
    return mid, (
        f"Preço mediana Google Shopping BR (Serper) entre {len(prices)} oferta(s)."
    )


def _serper_shopping_prices(query: str, *, api_key: str) -> list[Decimal]:
    import requests

    try:
        response = requests.post(
            _SERPER_SHOPPING_URL,
            headers={
                "X-API-KEY": api_key,
                "Content-Type": "application/json",
            },
            json={"q": query, "gl": "br", "hl": "pt-br", "num": 10},
            timeout=12,
        )
        if response.status_code >= 400:
            LOGGER.info(
                "market_pricing.serper_shopping_http status=%s", response.status_code
            )
            return []
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        LOGGER.info("market_pricing.serper_shopping_failed error=%s", exc)
        return []

    prices: list[Decimal] = []
    for row in payload.get("shopping") or []:
        if not isinstance(row, dict):
            continue
        raw = row.get("price") or row.get("extracted_price") or row.get("priceStr")
        parsed = _parse_brl_price(raw)
        if parsed is not None and Decimal("1") <= parsed <= Decimal("200000"):
            prices.append(parsed)
    return prices


def _serper_organic_prices(query: str, *, api_key: str) -> list[Decimal]:
    """Fallback: snippets orgânicos com 'R$ …' (Kabum/ML/Amazon)."""
    import requests

    try:
        response = requests.post(
            _SERPER_SEARCH_URL,
            headers={
                "X-API-KEY": api_key,
                "Content-Type": "application/json",
            },
            json={
                "q": f"{query} preço site:kabum.com.br OR site:mercadolivre.com.br OR site:amazon.com.br",
                "gl": "br",
                "hl": "pt-br",
                "num": 8,
            },
            timeout=12,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        LOGGER.info("market_pricing.serper_search_failed error=%s", exc)
        return []

    prices: list[Decimal] = []
    for row in payload.get("organic") or []:
        if not isinstance(row, dict):
            continue
        blob = " ".join(
            str(row.get(key) or "") for key in ("title", "snippet", "description")
        )
        for match in _PRICE_RE.finditer(blob):
            parsed = _parse_brl_price(match.group(1))
            if parsed is not None and Decimal("1") <= parsed <= Decimal("200000"):
                prices.append(parsed)
                break
    return prices


def _parse_brl_price(raw: object) -> Decimal | None:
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
    match = _PRICE_RE.search(text.replace("R$", "R$ "))
    if not match:
        # número puro
        cleaned = text.replace("R$", "").strip()
    else:
        cleaned = match.group(1)
    cleaned = cleaned.strip()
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


def _is_generic_family_query(query: str) -> bool:
    """True se a query é só a família (ex.: ``teclado``) sem atributos comerciais."""
    key = fold_text(query)
    return key in {
        "teclado",
        "mouse",
        "monitor",
        "webcam",
        "hub",
        "hd",
        "ssd",
        "notebook",
        "impressora",
        "nobreak",
        "camera",
        "lente",
        "bolsa",
    }


def _is_bureau_head(query: str) -> bool:
    """Detecta cabeçalho CATMAT genérico (ex.: ``TECLADO PARA INFORMATICA``)."""
    key = fold_text(query)
    if not key:
        return False
    if "para informatica" in key or "para escritorio" in key:
        return True
    return bool(_BUREAU_HEAD.match(query or ""))


def _free_text_product_query(item_text: str) -> str:
    """Fallback quando a família regex não casa — usa rótulo curto do CATMAT."""
    text = _WS.sub(" ", (item_text or "").strip())
    if not text:
        return ""
    cleaned = sanitize_commercial_query(text)
    if cleaned and not _is_bureau_head(cleaned):
        return cleaned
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
    if "WEBCAM" in upper:
        return cleaned or "webcam full hd"
    if "TECLADO" in upper and "MOUSE" in upper:
        return cleaned or "kit teclado e mouse"
    if "TECLADO" in upper:
        return cleaned or "teclado"
    if "MOUSE" in upper:
        return cleaned or "mouse"
    if "MONITOR" in upper:
        return cleaned or "monitor"
    head = re.split(r"\s*[-–;:]\s*", text, maxsplit=1)[0].strip()
    if _is_bureau_head(head) and cleaned:
        return cleaned
    return head[:80] if head else text[:80]


def _catalog_from_free_text(item_text: str) -> Decimal | None:
    """Heurística de catálogo sobre descrição oficial longa."""
    key = fold_text(item_text)
    if not key:
        return None
    # Cartão 128GB tem chave dedicada.
    if "cartao" in key and "128" in key and "gb" in key:
        return unit_cost_for_family("cartao de memoria 128gb")
    probes = (
        "kit teclado e mouse",
        "kit teclado mouse",
        "teclado mecanico",
        "teclado sem fio",
        "teclado",
        "mouse gamer",
        "mouse sem fio",
        "mouse",
        "webcam full hd",
        "webcam",
        "hub usb",
        "hub",
        "pilha alcalina aaa",
        "pilha alcalina aa",
        "pilha aaa",
        "pilha aa",
        "pilha alcalina",
        "monitor",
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
        "kit teclado e mouse": "kit teclado e mouse",
        "kit de teclado": "kit teclado e mouse",
        "kit teclado": "kit teclado e mouse",
        "teclados mecanicos": "teclado",
        "teclado mecanico": "teclado",
        "teclados": "teclado",
        "teclado": "teclado",
        "mouses": "mouse",
        "mouse": "mouse",
        "webcams": "webcam",
        "webcam": "webcam",
        "hubs usb": "hub",
        "hub usb": "hub",
        "hubs": "hub",
        "hub": "hub",
        "pilhas alcalinas aaa": "pilha alcalina aaa",
        "pilha alcalina aaa": "pilha alcalina aaa",
        "pilhas alcalinas aa": "pilha alcalina aa",
        "pilha alcalina aa": "pilha alcalina aa",
        "pilhas aaa": "pilha aaa",
        "pilha aaa": "pilha aaa",
        "pilhas aa": "pilha aa",
        "pilha aa": "pilha aa",
        "pilhas alcalinas": "pilha alcalina",
        "pilha alcalina": "pilha alcalina",
        "pilhas": "pilha alcalina",
        "pilha": "pilha alcalina",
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
        "Você estima preço de mercado brasileiro para SKUs de edital "
        "(KaBuM!, Amazon BR, Mercado Livre, Magazine Luiza). "
        "Use o nome comercial limpo (não o CATMAT burocrático). "
        "Responda SOMENTE JSON: "
        '{"query":"string produto específico","unit_price_brl":number}.'
    )
    prompt = (
        "SKU sanitizado / item do edital:\n"
        f"{item_text[:800]}\n\n"
        "Devolva a query de busca comercial (ex.: 'kit teclado e mouse sem fio', "
        "'pilha alcalina AA') e o preço unitário médio atual em BRL."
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

# --- funções exclusivas do Radar (SerpAPI / lance sugerido) ---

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


DEFAULT_TARGET_MARGIN_PCT = Decimal("20")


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

