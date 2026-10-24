"""Constantes e helpers do Pipeline Kanban (espelho da persistência localStorage).

A UI persiste em `localStorage` (`apex.dashboard.pipeline`) e no SQLite; estes
helpers garantem chaves/estágios canônicos e migração das labels antigas.
"""

from __future__ import annotations

from typing import Any

# Colunas canônicas do funil comercial (5 estágios)
PIPELINE_STAGES: tuple[str, ...] = (
    "oportunidades",
    "analise_edital",
    "em_cotacao",
    "proposta_enviada",
    "vencidas_ganhas",
)

PIPELINE_STAGE_LABELS: dict[str, str] = {
    "oportunidades": "Oportunidades",
    "analise_edital": "Análise de Edital & Margem",
    "em_cotacao": "Em Cotação de Fornecedores",
    "proposta_enviada": "Proposta Enviada / Aguardando Pregão",
    "vencidas_ganhas": "Vencidas / Ganhas (Homologado)",
}

# Migração do Kanban anterior (4 colunas + aliases legados)
_STAGE_ALIASES: dict[str, str] = {
    "identificada": "oportunidades",
    "cotada": "em_cotacao",
    "proposta": "proposta_enviada",
    "oportunidade": "oportunidades",
    "em cotacao": "em_cotacao",
    "em_cotação": "em_cotacao",
    "em cotacao de fornecedores": "em_cotacao",
    "proposta enviada": "proposta_enviada",
    "proposta_enviada_aguardando": "proposta_enviada",
    "aguardando_pregao": "proposta_enviada",
    "analise": "analise_edital",
    "analise_edital_margem": "analise_edital",
    "análise de edital": "analise_edital",
    "analise de edital": "analise_edital",
    "analise de edital & margem": "analise_edital",
    "vencidas": "vencidas_ganhas",
    "ganhas": "vencidas_ganhas",
    "vencidas/ganhas": "vencidas_ganhas",
    "homologado": "vencidas_ganhas",
}

DEFAULT_PIPELINE_STAGE = "oportunidades"
PIPELINE_STORAGE_KEY = "apex.dashboard.pipeline"


def normalize_pipeline_stage(stage: str | None) -> str:
    """Devolve estágio canônico; fallback = Oportunidades."""
    raw = (stage or "").strip().casefold()
    if not raw:
        return DEFAULT_PIPELINE_STAGE
    if raw in PIPELINE_STAGES:
        return raw
    aliased = _STAGE_ALIASES.get(raw)
    if aliased:
        return aliased
    # Labels com espaços / acentos leves
    folded = raw.replace("ç", "c").replace("ã", "a").replace("á", "a")
    folded = folded.replace("é", "e").replace("ê", "e").replace("&", " ")
    folded = "_".join(part for part in folded.replace("-", " ").split() if part)
    if folded in PIPELINE_STAGES:
        return folded
    aliased2 = _STAGE_ALIASES.get(folded)
    return aliased2 or DEFAULT_PIPELINE_STAGE


def migrate_pipeline_map(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Normaliza mapa control→entry (stage + campos mínimos)."""
    if not isinstance(raw, dict):
        return {}
    migrated: dict[str, dict[str, Any]] = {}
    for key, entry in raw.items():
        control = str(key or "").strip()
        if not control:
            continue
        if not isinstance(entry, dict):
            migrated[control] = {
                "control_number": control,
                "stage": DEFAULT_PIPELINE_STAGE,
            }
            continue
        stage = normalize_pipeline_stage(str(entry.get("stage") or ""))
        next_entry = dict(entry)
        next_entry["control_number"] = str(
            entry.get("control_number") or control
        ).strip() or control
        next_entry["stage"] = stage
        migrated[control] = next_entry
    return migrated


def set_pipeline_stage(
    pipeline: dict[str, Any] | None,
    control: str,
    stage: str,
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Atribui estágio a um controle; cria entry se necessário."""
    map_ = migrate_pipeline_map(pipeline)
    key = (control or "").strip()
    if not key:
        return map_
    canonical = normalize_pipeline_stage(stage)
    if key not in map_:
        base = {"control_number": key, "stage": canonical}
        if meta:
            base.update({k: v for k, v in meta.items() if k != "stage"})
        map_[key] = base
    else:
        map_[key] = {**map_[key], "stage": canonical}
    return map_


def add_to_pipeline(
    pipeline: dict[str, Any] | None,
    control: str,
    *,
    meta: dict[str, Any] | None = None,
    stage: str = DEFAULT_PIPELINE_STAGE,
) -> dict[str, dict[str, Any]]:
    """Insere (ou atualiza) um edital na coluna Oportunidades por padrão.

    Usado pelo CTA «Adicionar ao Pipeline» no Radar / detalhe. Se o controle
    já existir, preserva metadados e força o estágio pedido (default:
    oportunidades).
    """
    map_ = migrate_pipeline_map(pipeline)
    key = (control or "").strip()
    if not key:
        return map_
    canonical = normalize_pipeline_stage(stage)
    existing = dict(map_.get(key) or {})
    base: dict[str, Any] = {
        **existing,
        "control_number": key,
        "stage": canonical,
    }
    if meta:
        for field, value in meta.items():
            if field == "stage":
                continue
            if value is None and field in base:
                continue
            base[field] = value
    map_[key] = base
    return map_
