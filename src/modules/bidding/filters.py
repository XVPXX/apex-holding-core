"""Filtragem de contratações no escopo comercial de informática e suprimentos de TI."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal

from src.modules.bidding.pncp_client import BRASILIA, BiddingNotice

# Termos canônicos e a forma dobrada (sem acento) usada na busca.
_TERMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("notebook", re.compile(r"\bnotebooks?\b")),
    ("computador", re.compile(r"\bcomputadores?\b")),
    ("nobreak", re.compile(r"\b(?:nobreaks?|no[-\s]?breaks?)\b")),
    ("impressora", re.compile(r"\bimpressoras?\b")),
    ("licença de software", re.compile(r"\blicencas?\s+de\s+software\b")),
    ("equipamentos de TI", re.compile(r"\bequipamentos?\s+de\s+ti\b")),
)


def fold_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    without_marks = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return without_marks.casefold()


def matched_it_terms(*parts: str) -> tuple[str, ...]:
    """Devolve os termos do escopo presentes no objeto, sem correspondência parcial solta."""
    folded = fold_text(" ".join(part for part in parts if part))
    found: list[str] = []
    for label, pattern in _TERMS:
        if pattern.search(folded):
            found.append(label)
    return tuple(found)


def is_active(notice: BiddingNotice, *, today: date | None = None) -> bool:
    """Mantém contratações cujo recebimento de propostas ainda não encerrou."""
    current = today or datetime.now(BRASILIA).date()
    if notice.proposal_close_at is None:
        return True
    return notice.proposal_close_at.date() >= current


def overlaps_window(
    notice: BiddingNotice,
    *,
    start: date,
    end: date,
) -> bool:
    """Exige interseção entre a janela pedida e o período de propostas."""
    open_on = notice.proposal_open_at.date() if notice.proposal_open_at else None
    close_on = notice.proposal_close_at.date() if notice.proposal_close_at else None
    if open_on is None and close_on is None:
        return True
    if open_on is not None and open_on > end:
        return False
    if close_on is not None and close_on < start:
        return False
    return True


def filter_it_opportunities(
    notices: list[BiddingNotice],
    *,
    start: date,
    end: date,
    today: date | None = None,
) -> list[BiddingNotice]:
    """Seleciona só oportunidades ativas cujo objeto cai no escopo de TI."""
    selected: list[BiddingNotice] = []
    for notice in notices:
        if not is_active(notice, today=today) or not overlaps_window(
            notice, start=start, end=end
        ):
            continue
        terms = matched_it_terms(notice.object_text, notice.complementary_info)
        if not terms:
            continue
        selected.append(notice.model_copy(update={"matched_terms": terms}))
    return selected


def select_best_opportunities(
    notices: list[BiddingNotice],
    *,
    limit: int = 5,
) -> list[BiddingNotice]:
    """Prioriza valor estimado e, em seguida, o encerramento mais próximo."""
    if limit < 1:
        return []

    def sort_key(notice: BiddingNotice) -> tuple[int, Decimal, datetime]:
        close_at = notice.proposal_close_at or datetime.max.replace(tzinfo=BRASILIA)
        if notice.estimated_value is None:
            return (1, Decimal(0), close_at)
        return (0, -notice.estimated_value, close_at)

    return sorted(notices, key=sort_key)[:limit]
