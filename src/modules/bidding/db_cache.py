"""Camada local SQLite (SQLAlchemy) para avisos PNCP — leitura rápida do dashboard."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Sequence

from sqlalchemy import (
    DateTime,
    Numeric,
    String,
    Text,
    create_engine,
    delete,
    func,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from src.modules.bidding.pncp_client import BRASILIA, BiddingNotice

LOGGER = logging.getLogger("src.modules.bidding.db_cache")

# Env: caminho absoluto ou relativo do arquivo SQLite (gitignored).
DB_PATH_ENV = "APEX_BIDDING_DB_PATH"
DEFAULT_DB_RELATIVE = Path("var") / "bidding_cache.sqlite3"

_ENGINE_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}


class Base(DeclarativeBase):
    """Base ORM."""


class CachedNoticeRow(Base):
    """Persistência de um aviso PNCP com fidelidade dos campos oficiais usados na UI."""

    __tablename__ = "bidding_notices"

    control_number: Mapped[str] = mapped_column(String(128), primary_key=True)
    object_text: Mapped[str] = mapped_column(Text, default="")
    complementary_info: Mapped[str] = mapped_column(Text, default="")
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    proposal_open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    proposal_close_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # data_encerramento / prazo de propostas
    status_name: Mapped[str] = mapped_column(String(128), default="")
    modality_name: Mapped[str] = mapped_column(String(128), default="")
    agency_name: Mapped[str] = mapped_column(String(512), default="")  # órgão
    uf: Mapped[str] = mapped_column(String(8), default="")
    municipality: Mapped[str] = mapped_column(String(256), default="")
    source_url: Mapped[str] = mapped_column(String(1024), default="")
    matched_terms: Mapped[str] = mapped_column(Text, default="")  # CSV
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


def default_db_path() -> Path:
    """Resolve o caminho do SQLite: `APEX_BIDDING_DB_PATH` ou `var/bidding_cache.sqlite3`."""
    configured = (os.getenv(DB_PATH_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    # Prefer project-relative var/ when CWD is the repo; else tmp.
    project_var = Path.cwd() / DEFAULT_DB_RELATIVE
    try:
        project_var.parent.mkdir(parents=True, exist_ok=True)
        return project_var.resolve()
    except OSError:
        fallback = Path(os.getenv("TMPDIR") or "/tmp") / "apex-holding-bidding-cache.sqlite3"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback.resolve()


def _sqlite_url(path: Path) -> str:
    return f"sqlite:///{path}"


def get_engine(db_path: str | Path | None = None) -> Engine:
    """Engine SQLite thread-safe (check_same_thread=False) com create_all."""
    path = Path(db_path).expanduser().resolve() if db_path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = str(path)
    with _ENGINE_LOCK:
        engine = _ENGINES.get(key)
        if engine is None:
            engine = create_engine(
                _sqlite_url(path),
                connect_args={"check_same_thread": False},
                pool_pre_ping=True,
            )
            Base.metadata.create_all(engine)
            _ENGINES[key] = engine
            LOGGER.info("db_cache.ready path=%s", key)
        return engine


def reset_engines() -> None:
    """Fecha engines em cache (testes)."""
    with _ENGINE_LOCK:
        for engine in _ENGINES.values():
            engine.dispose()
        _ENGINES.clear()


class BiddingDbCache:
    """Upsert / query de avisos PNCP no SQLite local."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = (
            Path(db_path).expanduser().resolve() if db_path else default_db_path()
        )
        self._engine = get_engine(self.db_path)
        self._Session = sessionmaker(bind=self._engine, expire_on_commit=False)

    def session(self) -> Session:
        return self._Session()

    def count(self) -> int:
        """Número de avisos persistidos."""
        with self.session() as session:
            return int(
                session.scalar(select(func.count()).select_from(CachedNoticeRow)) or 0
            )

    def count_notices(self) -> int:
        """Alias de `count()`."""
        return self.count()

    def upsert_notices(self, notices: Sequence[BiddingNotice]) -> int:
        """Insere ou atualiza por `control_number`. Retorna quantidade processada."""
        if not notices:
            return 0
        now = datetime.now(BRASILIA)
        written = 0
        with self.session() as session:
            for notice in notices:
                key = (notice.control_number or "").strip()
                if not key:
                    continue
                row = session.get(CachedNoticeRow, key)
                if row is None:
                    row = CachedNoticeRow(control_number=key)
                    session.add(row)
                row.object_text = notice.object_text or ""
                row.complementary_info = notice.complementary_info or ""
                row.estimated_value = notice.estimated_value
                row.proposal_open_at = notice.proposal_open_at
                row.proposal_close_at = notice.proposal_close_at
                row.status_name = notice.status_name or ""
                row.modality_name = notice.modality_name or ""
                row.agency_name = notice.agency_name or ""
                row.uf = (notice.uf or "").strip().upper()
                row.municipality = notice.municipality or ""
                row.source_url = notice.source_url or ""
                row.matched_terms = ",".join(notice.matched_terms or ())
                row.updated_at = now
                written += 1
            session.commit()
        LOGGER.debug("db_cache.upsert count=%s path=%s", written, self.db_path)
        return written

    def get_by_control(self, control_number: str) -> BiddingNotice | None:
        key = (control_number or "").strip()
        if not key:
            return None
        with self.session() as session:
            row = session.get(CachedNoticeRow, key)
            if row is None:
                return None
            return _row_to_notice(row)

    def list_all(self, *, limit: int | None = None) -> list[BiddingNotice]:
        with self.session() as session:
            stmt = select(CachedNoticeRow).order_by(CachedNoticeRow.proposal_close_at.asc())
            if limit is not None:
                stmt = stmt.limit(max(0, int(limit)))
            rows = session.scalars(stmt).all()
            return [_row_to_notice(row) for row in rows]

    def query(
        self,
        *,
        search: str = "",
        uf: str = "",
        limit: int | None = None,
    ) -> list[BiddingNotice]:
        """Consulta local com filtros leves (UF + LIKE no texto). Filtros finos ficam no dashboard."""
        from sqlalchemy import or_

        with self.session() as session:
            stmt = select(CachedNoticeRow)
            cleaned_uf = (uf or "").strip().upper()
            if cleaned_uf and cleaned_uf not in ("ALL", "*"):
                stmt = stmt.where(CachedNoticeRow.uf == cleaned_uf)
            term = (search or "").strip()
            if term:
                like = f"%{term}%"
                stmt = stmt.where(
                    or_(
                        CachedNoticeRow.control_number.ilike(like),
                        CachedNoticeRow.object_text.ilike(like),
                        CachedNoticeRow.agency_name.ilike(like),
                        CachedNoticeRow.complementary_info.ilike(like),
                    )
                )
            stmt = stmt.order_by(CachedNoticeRow.proposal_close_at.asc().nulls_last())
            if limit is not None:
                stmt = stmt.limit(max(0, int(limit)))
            rows = session.scalars(stmt).all()
            return [_row_to_notice(row) for row in rows]

    def clear(self) -> None:
        with self.session() as session:
            session.execute(delete(CachedNoticeRow))
            session.commit()

    def overview(self, *, today: datetime | None = None) -> dict:
        """KPIs agregados do cache SQLite para o Dashboard home.

        Retorna counts, UFs distintas, soma de valor estimado, últimos sync e
        uma amostra de oportunidades de alto sinal (ativas, maior valor).
        """
        from src.modules.bidding.filters import is_active

        now = today or datetime.now(BRASILIA)
        day = now.date() if hasattr(now, "date") else now
        with self.session() as session:
            rows = list(session.scalars(select(CachedNoticeRow)).all())
            last_sync = session.scalar(select(func.max(CachedNoticeRow.updated_at)))
        notices = [_row_to_notice(row) for row in rows]
        ufs = sorted(
            {
                (n.uf or "").strip().upper()
                for n in notices
                if (n.uf or "").strip()
            }
        )
        municipalities = sorted(
            {
                (n.municipality or "").strip()
                for n in notices
                if (n.municipality or "").strip()
            },
            key=lambda name: name.casefold(),
        )
        active = [n for n in notices if is_active(n, today=day)]
        total = sum(
            (n.estimated_value for n in notices if n.estimated_value is not None),
            Decimal("0"),
        )
        active_total = sum(
            (n.estimated_value for n in active if n.estimated_value is not None),
            Decimal("0"),
        )
        # High-signal: ativas ordenadas por valor desc, depois encerramento.
        ranked = sorted(
            active,
            key=lambda n: (
                -(n.estimated_value or Decimal("0")),
                n.proposal_close_at or datetime.max.replace(tzinfo=BRASILIA),
            ),
        )[:8]
        highlights = [
            {
                "control_number": n.control_number,
                "agency_name": n.agency_name,
                "uf": n.uf,
                "municipality": n.municipality,
                "estimated_value": (
                    f"{n.estimated_value:.2f}" if n.estimated_value is not None else None
                ),
                "proposal_close_at": (
                    n.proposal_close_at.isoformat() if n.proposal_close_at else None
                ),
                "object_preview": (n.object_text or "")[:160],
                "detail_path": f"/bidding/{n.control_number}",
            }
            for n in ranked
        ]
        return {
            "total_count": len(notices),
            "active_count": len(active),
            "uf_count": len(ufs),
            "municipality_count": len(municipalities),
            "available_ufs": ufs,
            "available_municipalities": municipalities,
            "estimated_pipeline_value": f"{total:.2f}" if notices else "0.00",
            "active_pipeline_value": f"{active_total:.2f}" if active else "0.00",
            "last_sync": last_sync.isoformat() if last_sync else None,
            "highlights": highlights,
        }


def _row_to_notice(row: CachedNoticeRow) -> BiddingNotice:
    terms = tuple(
        part.strip()
        for part in (row.matched_terms or "").split(",")
        if part.strip()
    )
    value = row.estimated_value
    if value is not None and not isinstance(value, Decimal):
        try:
            value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            value = None
    return BiddingNotice(
        control_number=row.control_number,
        object_text=row.object_text or "",
        complementary_info=row.complementary_info or "",
        estimated_value=value,
        proposal_open_at=row.proposal_open_at,
        proposal_close_at=row.proposal_close_at,
        status_name=row.status_name or "",
        modality_name=row.modality_name or "",
        agency_name=row.agency_name or "",
        uf=row.uf or "",
        municipality=row.municipality or "",
        source_url=row.source_url or "",
        matched_terms=terms,
    )


def countdown_fields(
    close_at: datetime | None,
    *,
    now: datetime | None = None,
) -> dict[str, int | str | None]:
    """Campos de contagem regressiva a partir de `data_encerramento` / proposal_close_at.

    Retorna `seconds_remaining` (int|None) e `countdown_label` (str legível).
    """
    if close_at is None:
        return {"seconds_remaining": None, "countdown_label": "—"}
    current = now or datetime.now(BRASILIA)
    aware = close_at
    if aware.tzinfo is None:
        aware = aware.replace(tzinfo=BRASILIA)
    current_aware = current if current.tzinfo else current.replace(tzinfo=BRASILIA)
    delta = aware.astimezone(BRASILIA) - current_aware.astimezone(BRASILIA)
    seconds = int(delta.total_seconds())
    if seconds <= 0:
        return {"seconds_remaining": 0, "countdown_label": "Encerrado"}
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    if not days and not hours:
        parts.append(f"{secs}s")
    label = " ".join(parts) if parts else f"{secs}s"
    return {"seconds_remaining": seconds, "countdown_label": label}
