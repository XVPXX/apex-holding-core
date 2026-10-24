"""Dataset curado dos 853 municípios de Minas Gerais (UF=MG).

Fonte: códigos IBGE (codigo_uf=31). Usado no autocomplete do Radar
quando a UF filtrada é MG — não depende do cache SQLite.
"""

from __future__ import annotations

import json
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_PATH = Path(__file__).resolve().parent / "data" / "mg_municipalities.json"

# Contagem oficial IBGE de municípios de MG
MG_MUNICIPALITY_COUNT = 853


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


def municipalities_for_uf(
    uf: str,
    *,
    fallback: list[str] | tuple[str, ...] | None = None,
    query: str = "",
    limit: int | None = None,
) -> dict[str, Any]:
    """Resolve lista de municípios para a UF.

    MG → dataset completo (853). Demais UFs → `fallback` (ex.: cache SQLite).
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
        }
    base = [str(n).strip() for n in (fallback or []) if str(n).strip()]
    needle = fold_name(query)
    if needle:
        base = [n for n in base if needle in fold_name(n)]
    base = sorted(base, key=fold_name)
    if limit is not None and limit >= 0:
        base = base[:limit]
    return {
        "uf": code,
        "source": "cache" if fallback is not None else "none",
        "count": len(fallback or []),
        "matched": len(base),
        "names": base,
    }
