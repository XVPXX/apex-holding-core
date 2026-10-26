"""Classificação semântica pós-busca (agnóstica de setor).

As tags são atribuídas **depois** do retorno do PNCP, lendo o objeto do edital.
Nunca alimentam o parâmetro `q` da API — a busca permanece paramétrica/nativa.
"""

from __future__ import annotations

from typing import Literal

from src.modules.bidding.arbitrage_engine import (
    ObjectNature,
    classify_object_nature,
    nature_skips_goods_cogs,
)
from src.modules.bidding.filters import fold_text
from src.modules.bidding.pncp_client import BiddingNotice

SemanticCategory = Literal[
    "Tecnologia",
    "Saúde",
    "Alimentação",
    "Obras",
    "Serviços Contínuos",
    "Locação/Imóvel",
    "Veículos",
    "Educação",
    "Geral",
]

# Sinais de leitura do objeto — só para rotular, nunca para montar `q`.
_CATEGORY_CUES: tuple[tuple[SemanticCategory, tuple[str, ...]], ...] = (
    (
        "Tecnologia",
        (
            "informatica",
            "notebook",
            "computador",
            "software",
            "servidor",
            "impressora",
            "nobreak",
            "rede",
            "licenca de software",
            "datacenter",
            "ti ",
            " tecnologia",
        ),
    ),
    (
        "Saúde",
        (
            "medicamento",
            "hospitalar",
            "hospital",
            "insumo medico",
            "correlato",
            "farmacia",
            "ubs ",
            "saude",
            "odontolog",
        ),
    ),
    (
        "Alimentação",
        (
            "genero alimenticio",
            "alimenticio",
            "merenda",
            "refeicao",
            "lanche",
            "hortifruti",
            "cesta basica",
        ),
    ),
    (
        "Obras",
        (
            "obra civil",
            "construcao",
            "reforma",
            "paviment",
            "engenharia",
            "edificacao",
            "infraestrutura",
        ),
    ),
    (
        "Veículos",
        (
            "veiculo",
            "automovel",
            "caminhao",
            "onibus",
            "pneu",
            "frota",
            "combustivel",
            "autopeca",
        ),
    ),
    (
        "Educação",
        (
            "escolar",
            "escola",
            "universidade",
            "aluno",
            "didatico",
            "educacao",
        ),
    ),
    (
        "Serviços Contínuos",
        (
            "prestacao de servico",
            "servicos continuados",
            "limpeza",
            "vigilancia",
            "portaria",
            "manutencao predial",
            "conservacao",
            "copeiragem",
        ),
    ),
)


def classify_semantic_category(
    object_text: str,
    *,
    complementary_info: str = "",
    modality_name: str = "",
) -> tuple[SemanticCategory, ObjectNature]:
    """Lê a descrição e devolve (tag dinâmica, natureza do objeto)."""
    nature = classify_object_nature(
        object_text,
        modality_name=modality_name,
        complementary_info=complementary_info,
    )
    if nature in ("concession", "rental"):
        return "Locação/Imóvel", nature

    blob = fold_text(
        " ".join(
            part
            for part in (object_text or "", complementary_info or "", modality_name or "")
            if part
        )
    )
    if not blob:
        return "Geral", nature

    best: SemanticCategory = "Geral"
    best_score = 0
    for label, cues in _CATEGORY_CUES:
        score = sum(1 for cue in cues if cue in blob)
        if score > best_score:
            best_score = score
            best = label
    return best, nature


def classify_notice_semantics(notice: BiddingNotice) -> dict[str, str | bool]:
    """Payload pronto para serialização da listagem / detalhe."""
    category, nature = classify_semantic_category(
        notice.object_text or "",
        complementary_info=notice.complementary_info or "",
        modality_name=notice.modality_name or "",
    )
    return {
        "category_tag": category,
        "object_nature": nature,
        "skip_goods_cogs": nature_skips_goods_cogs(nature),
    }


def matches_registro_preco(notice: BiddingNotice) -> bool:
    """Heurística local de SRP (API pública ignora o param na prática)."""
    blob = fold_text(
        " ".join(
            part
            for part in (
                notice.object_text or "",
                notice.complementary_info or "",
                notice.modality_name or "",
            )
            if part
        )
    )
    if not blob:
        return False
    return any(
        token in blob
        for token in (
            "registro de preco",
            "sistema de registro de preco",
            "ata de registro de preco",
            " srp ",
            "srp)",
            "(srp",
        )
    )
