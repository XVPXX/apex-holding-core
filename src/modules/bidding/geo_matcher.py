"""Geo / logística: distância HQ Muriaé-MG e badge de baixo custo logístico.

Usa haversine + dataset curado de municípios da Zona da Mata (MG) e
Norte Fluminense (RJ). Quando a cidade não está no dataset, tenta inferir
pelo nome do órgão e faz fallback gracioso (sem badge).
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

# Sede logística Apex Holding — Muriaé / MG
HQ_CITY = "Muriaé"
HQ_UF = "MG"
HQ_LAT = -21.1306
HQ_LON = -42.3664

# Raio prioritário (~Zona da Mata MG + Norte Fluminense RJ)
PRIORITY_RADIUS_KM = 150.0

LOGISTICS_BADGE_LABEL = "Baixo Custo Logístico"

# Dataset prático: município → (lat, lon, uf). Coordenadas aproximadas.
# Foco no raio de ~150 km de Muriaé + âncoras regionais conhecidas.
_CITY_COORDS: dict[str, tuple[float, float, str]] = {
    # Sede
    "muriae": (-21.1306, -42.3664, "MG"),
    # Zona da Mata / MG
    "vicosa": (-20.7539, -42.8819, "MG"),
    "uba": (-21.1200, -42.9428, "MG"),
    "cataguases": (-21.3892, -42.6897, "MG"),
    "leopoldina": (-21.5319, -42.6428, "MG"),
    "juiz de fora": (-21.7642, -43.3503, "MG"),
    "alem paraiba": (-21.8878, -42.7042, "MG"),
    "mirai": (-21.0583, -42.6139, "MG"),
    "eugenopolis": (-21.1000, -42.1833, "MG"),
    "patrocinio do muriae": (-21.1500, -42.2167, "MG"),
    "manhuacu": (-20.2581, -42.0336, "MG"),
    "caratinga": (-19.7897, -42.1392, "MG"),
    "ponte nova": (-20.4164, -42.9086, "MG"),
    "visconde do rio branco": (-21.0103, -42.8406, "MG"),
    "tocantins": (-21.1758, -43.0194, "MG"),
    "recreio": (-21.5250, -42.4689, "MG"),
    "guidoval": (-21.1550, -42.7986, "MG"),
    "sao joao nepomuceno": (-21.5381, -43.0111, "MG"),
    "rio pomba": (-21.2750, -43.1750, "MG"),
    "santos dumont": (-21.4564, -43.5525, "MG"),
    "barbacena": (-21.2258, -43.7736, "MG"),
    "murahe": (-21.1306, -42.3664, "MG"),  # grafia residual
    "laje do muriae": (-21.2097, -42.1297, "RJ"),
    # Norte Fluminense / Noroeste Fluminense (RJ)
    "itaperuna": (-21.2050, -41.8878, "RJ"),
    "campos dos goytacazes": (-21.7622, -41.3181, "RJ"),
    "santo antonio de padua": (-21.5397, -42.1800, "RJ"),
    "bom jesus do itabapoana": (-21.1339, -41.6800, "RJ"),
    "natividade": (-21.0422, -41.9733, "RJ"),
    "porciuncula": (-20.9628, -42.0406, "RJ"),
    "miracema": (-21.4122, -42.1969, "RJ"),
    "sao fidelis": (-21.6481, -41.7469, "RJ"),
    "cambuci": (-21.5753, -41.9108, "RJ"),
    "itaocara": (-21.6744, -42.0819, "RJ"),
    "cardoso moreira": (-21.4947, -41.6156, "RJ"),
    "italva": (-21.4208, -41.6906, "RJ"),
    "varre sai": (-20.9278, -41.8700, "RJ"),
}

_AGENCY_CITY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\bprefeitura\s+(?:municipal\s+)?(?:da|de|do)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bmunic[ií]pio\s+(?:da|de|do)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bc[aâ]mara\s+(?:municipal\s+)?(?:da|de|do)\s+(.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsecretaria\s+(?:municipal\s+)?(?:da|de|do)\s+.+?\s+(?:da|de|do)\s+(.+)$",
        re.IGNORECASE,
    ),
)


def fold_city(value: str) -> str:
    """Normaliza nome de município para lookup (sem acento, lower, espaços)."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    cleaned = re.sub(r"[^a-z0-9\s]", " ", without_marks.casefold())
    return re.sub(r"\s+", " ", cleaned).strip()


def haversine_km(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    """Distância em km entre dois pontos WGS84 (fórmula de haversine)."""
    radius = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def lookup_city_coords(
    municipality: str,
    uf: str = "",
) -> tuple[float, float] | None:
    """Resolve lat/lon no dataset curado; None se desconhecido."""
    key = fold_city(municipality)
    if not key:
        return None
    entry = _CITY_COORDS.get(key)
    if entry is None:
        return None
    lat, lon, city_uf = entry
    wanted = (uf or "").strip().upper()
    if wanted and city_uf and wanted != city_uf:
        return None
    return (lat, lon)


def infer_municipality_from_agency(agency_name: str) -> str:
    """Tenta extrair município do nome do órgão (prefeitura/câmara/etc.)."""
    text = (agency_name or "").strip()
    if not text:
        return ""
    for pattern in _AGENCY_CITY_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        candidate = match.group(1).strip(" .-–—")
        # Corta sufixos comuns (" - MG", "/MG", " MG")
        candidate = re.split(r"\s*[-/|]\s*", candidate, maxsplit=1)[0].strip()
        candidate = re.sub(r"\s+\b(?:MG|RJ|ES|SP|BA|PR|DF)\b\s*$", "", candidate, flags=re.I)
        if candidate and len(candidate) >= 3:
            return candidate.title() if candidate.islower() else candidate
    return ""


def resolve_municipality(
    *,
    municipality: str = "",
    agency_name: str = "",
    uf: str = "",
) -> str:
    """Município explícito ou inferido; string vazia se impossível."""
    direct = (municipality or "").strip()
    if direct:
        return direct
    inferred = infer_municipality_from_agency(agency_name)
    if inferred:
        return inferred
    # HQ shortcut quando UF=MG e órgão menciona Muriaé no texto bruto
    hay = fold_city(f"{agency_name} {municipality}")
    if "muriae" in hay and (not uf or uf.strip().upper() == "MG"):
        return HQ_CITY
    return ""


@dataclass(frozen=True)
class LogisticsAssessment:
    """Resultado da avaliação logística relativa à HQ Muriaé/MG."""

    municipality: str
    uf: str
    distance_km: float | None
    known_city: bool
    low_logistics_cost: bool
    badge_label: str

    @property
    def within_priority_radius(self) -> bool:
        return self.low_logistics_cost


def assess_logistics(
    *,
    municipality: str = "",
    agency_name: str = "",
    uf: str = "",
    radius_km: float = PRIORITY_RADIUS_KM,
) -> LogisticsAssessment:
    """Identifica município e estima distância à HQ; badge se ≤ raio."""
    cleaned_uf = (uf or "").strip().upper()
    city = resolve_municipality(
        municipality=municipality,
        agency_name=agency_name,
        uf=cleaned_uf,
    )
    coords = lookup_city_coords(city, cleaned_uf) if city else None
    if coords is None and city:
        # Retry sem filtro de UF (dataset único por nome)
        coords = lookup_city_coords(city, "")
    if coords is None:
        return LogisticsAssessment(
            municipality=city,
            uf=cleaned_uf,
            distance_km=None,
            known_city=False,
            low_logistics_cost=False,
            badge_label="",
        )
    distance = round(haversine_km(HQ_LAT, HQ_LON, coords[0], coords[1]), 1)
    low_cost = distance <= float(radius_km)
    resolved_uf = cleaned_uf
    if not resolved_uf:
        entry = _CITY_COORDS.get(fold_city(city))
        if entry:
            resolved_uf = entry[2]
    return LogisticsAssessment(
        municipality=city,
        uf=resolved_uf,
        distance_km=distance,
        known_city=True,
        low_logistics_cost=low_cost,
        badge_label=LOGISTICS_BADGE_LABEL if low_cost else "",
    )


def logistics_fields_for_notice(
    *,
    municipality: str = "",
    agency_name: str = "",
    uf: str = "",
) -> dict[str, object]:
    """Campos prontos para serialização no dashboard/detail."""
    assessment = assess_logistics(
        municipality=municipality,
        agency_name=agency_name,
        uf=uf,
    )
    return {
        "municipality": assessment.municipality,
        "distance_km": assessment.distance_km,
        "low_logistics_cost": assessment.low_logistics_cost,
        "logistics_badge": assessment.badge_label,
    }
