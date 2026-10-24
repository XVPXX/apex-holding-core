"""Datasets de municípios para autocomplete do Radar.

- MG: 853 oficiais IBGE (`mg_municipalities.json`)
- Demais UFs: chunks on-demand em `data/uf_municipalities/{uf}.json`
  (lista completa IBGE por estado; evita um dump único do Brasil).
- Fallback: IBGE lite + cache SQLite se o chunk estiver ausente.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

LOGGER = logging.getLogger(__name__)

DATA_PATH = Path(__file__).resolve().parent / "data" / "mg_municipalities.json"
IBGE_LITE_PATH = Path(__file__).resolve().parent / "data" / "ibge_lite_municipalities.json"
UF_CHUNKS_DIR = Path(__file__).resolve().parent / "data" / "uf_municipalities"

# Contagem oficial IBGE de municípios de MG
MG_MUNICIPALITY_COUNT = 853

# Contagens oficiais IBGE (aproximadas / dataset embutido) — usadas em testes.
UF_EXPECTED_MIN: dict[str, int] = {
    "AC": 22,
    "AL": 100,
    "AM": 60,
    "AP": 16,
    "BA": 400,
    "CE": 180,
    "DF": 1,
    "ES": 70,
    "GO": 240,
    "MA": 200,
    "MG": 853,
    "MS": 70,
    "MT": 140,
    "PA": 140,
    "PB": 220,
    "PE": 180,
    "PI": 220,
    "PR": 390,
    "RJ": 90,
    "RN": 160,
    "RO": 50,
    "RR": 15,
    "RS": 490,
    "SC": 290,
    "SE": 70,
    "SP": 640,
    "TO": 130,
}


def fold_name(value: str) -> str:
    """Normaliza nome para filtro/autocomplete (sem acento, lower)."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return " ".join(without_marks.casefold().split())


@lru_cache(maxsize=1)
def load_mg_municipalities() -> tuple[dict[str, Any], ...]:
    """Carrega o JSON embutido; falha alto se o dataset estiver incompleto."""
    if not DATA_PATH.is_file():
        raise FileNotFoundError(f"Dataset MG ausente: {DATA_PATH}")
    payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    rows = payload.get("municipalities") or []
    if not isinstance(rows, list) or len(rows) < MG_MUNICIPALITY_COUNT:
        raise ValueError(
            f"Dataset MG incompleto: esperado ≥{MG_MUNICIPALITY_COUNT}, "
            f"obtido {len(rows) if isinstance(rows, list) else type(rows)}"
        )
    cleaned: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        cleaned.append(
            {
                "name": name,
                "ibge": int(row["ibge"]) if row.get("ibge") is not None else None,
                "lat": float(row["lat"]) if row.get("lat") is not None else None,
                "lon": float(row["lon"]) if row.get("lon") is not None else None,
            }
        )
    cleaned.sort(key=lambda item: fold_name(str(item["name"])))
    if len(cleaned) < MG_MUNICIPALITY_COUNT:
        raise ValueError(
            f"Dataset MG após limpeza: {len(cleaned)} < {MG_MUNICIPALITY_COUNT}"
        )
    return tuple(cleaned)


@lru_cache(maxsize=1)
def load_ibge_lite() -> dict[str, tuple[str, ...]]:
    """Capitais + polos regionais por UF (exceto MG, que usa dataset completo)."""
    if not IBGE_LITE_PATH.is_file():
        return {}
    payload = json.loads(IBGE_LITE_PATH.read_text(encoding="utf-8"))
    raw = payload.get("municipalities") or {}
    if not isinstance(raw, dict):
        return {}
    result: dict[str, tuple[str, ...]] = {}
    for uf, names in raw.items():
        code = str(uf or "").strip().upper()
        if not code or not isinstance(names, list):
            continue
        cleaned = sorted(
            {str(n).strip() for n in names if str(n).strip()},
            key=fold_name,
        )
        if cleaned:
            result[code] = tuple(cleaned)
    return result


@lru_cache(maxsize=32)
def load_uf_chunk(uf: str) -> tuple[str, ...]:
    """Carrega chunk on-demand com todos os municípios oficiais da UF."""
    code = (uf or "").strip().upper()
    if not code or code == "MG":
        return ()
    path = UF_CHUNKS_DIR / f"{code.lower()}.json"
    if not path.is_file():
        LOGGER.debug("uf_chunk_missing uf=%s path=%s", code, path)
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        LOGGER.warning("uf_chunk_read_failed uf=%s error=%s", code, exc)
        return ()
    names_raw = payload.get("names") or []
    if not isinstance(names_raw, list):
        return ()
    cleaned = sorted(
        {str(n).strip() for n in names_raw if str(n).strip()},
        key=fold_name,
    )
    return tuple(cleaned)


def mg_municipality_names() -> tuple[str, ...]:
    """Lista ordenada só com nomes oficiais."""
    return tuple(str(row["name"]) for row in load_mg_municipalities())


def filter_mg_municipalities(
    query: str = "",
    *,
    limit: int | None = None,
) -> list[str]:
    """Filtra municípios MG por substring (fold). Vazio = todos (até limit)."""
    needle = fold_name(query)
    names = mg_municipality_names()
    if needle:
        names = tuple(name for name in names if needle in fold_name(name))
    if limit is not None and limit >= 0:
        return list(names[:limit])
    return list(names)


def filter_names(
    names: Sequence[str],
    query: str = "",
    *,
    limit: int | None = None,
) -> list[str]:
    needle = fold_name(query)
    base = [str(n).strip() for n in names if str(n).strip()]
    if needle:
        base = [n for n in base if needle in fold_name(n)]
    base = sorted(set(base), key=fold_name)
    if limit is not None and limit >= 0:
        return base[:limit]
    return base


def municipalities_for_uf(
    uf: str,
    *,
    fallback: list[str] | tuple[str, ...] | None = None,
    query: str = "",
    limit: int | None = None,
) -> dict[str, Any]:
    """Resolve lista de municípios para a UF.

    MG → dataset completo (853).
    Demais → chunk IBGE on-demand ∪ lite ∪ cache SQLite.
    """
    code = (uf or "").strip().upper()
    if code == "MG":
        names = filter_mg_municipalities(query, limit=limit)
        return {
            "uf": "MG",
            "source": "mg_dataset",
            "count": len(mg_municipality_names()),
            "matched": len(names),
            "names": names,
            "free_text": True,
        }

    chunk = list(load_uf_chunk(code))
    lite = list(load_ibge_lite().get(code, ()))
    cache_names = [str(n).strip() for n in (fallback or []) if str(n).strip()]
    merged = list(dict.fromkeys([*chunk, *lite, *cache_names]))
    names = filter_names(merged, query, limit=limit)
    sources: list[str] = []
    if chunk:
        sources.append("ibge_chunk")
    if lite:
        sources.append("ibge_lite")
    if cache_names:
        sources.append("cache")
    source = "+".join(sources) if sources else "none"
    return {
        "uf": code,
        "source": source,
        "count": len(merged),
        "matched": len(names),
        "names": names,
        "free_text": True,
        "chunk_count": len(chunk),
        "lite_count": len(lite),
        "cache_count": len(cache_names),
    }
