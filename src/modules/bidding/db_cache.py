"""Camada local SQLite (SQLAlchemy) para avisos PNCP — leitura rápida do dashboard.

Também persiste Favoritas e Pipeline Kanban (funil comercial) e aplica TTL
configurável (`APEX_CACHE_TTL_DAYS`) com proteção a controles favoritos/pipeline.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import (
    DateTime,
    Numeric,
    String,
    Text,
    create_engine,
    delete,
    event,
    func,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from src.modules.bidding.pipeline_kanban import (
    DEFAULT_PIPELINE_STAGE,
    PIPELINE_STAGES,
    normalize_pipeline_stage,
)
from src.modules.bidding.pncp_client import BRASILIA, BiddingNotice

LOGGER = logging.getLogger("src.modules.bidding.db_cache")

# Env: caminho absoluto ou relativo do arquivo SQLite (gitignored).
DB_PATH_ENV = "APEX_BIDDING_DB_PATH"
CACHE_TTL_DAYS_ENV = "APEX_CACHE_TTL_DAYS"
DEFAULT_CACHE_TTL_DAYS = 30
DEFAULT_DB_RELATIVE = Path("var") / "bidding_cache.sqlite3"

# Tokens dos chips do Radar → sinônimos para filtrar destaques do Dashboard.
INTEREST_CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "tecnologia": (
        "tecnologia",
        " informatica",
        "informática",
        "notebook",
        "computador",
        "software",
        "servidor",
        "ssd",
        "ti ",
        " ti",
        "rede",
        "impressora",
        "nobreak",
        "licenca",
        "licença",
    ),
    "obra": (
        "obra",
        "engenharia",
        "construcao",
        "construção",
        "reforma",
        "paviment",
        "edific",
    ),
    "veiculo": (
        "veiculo",
        "veículo",
        "autopeca",
        "autopeça",
        "automovel",
        "automóvel",
        "caminhao",
        "caminhão",
        "frota",
        "onibus",
        "ônibus",
    ),
    "saude": (
        "saude",
        "saúde",
        "hospital",
        "medicamento",
        "insumo",
        "medico",
        "médico",
        "farmac",
        "ambulator",
    ),
    "servicos": (
        "servico",
        "serviço",
        "limpeza",
        "vigilancia",
        "vigilância",
        "manutencao",
        "manutenção",
        "terceiriz",
    ),
}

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


class FavoriteRow(Base):
    """Favoritas do funil comercial (persistência server-side)."""

    __tablename__ = "bidding_favorites"

    control_number: Mapped[str] = mapped_column(String(128), primary_key=True)
    agency_name: Mapped[str] = mapped_column(String(512), default="")
    uf: Mapped[str] = mapped_column(String(8), default="")
    municipality: Mapped[str] = mapped_column(String(256), default="")
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    proposal_close_at: Mapped[str] = mapped_column(String(64), default="")
    executive_summary: Mapped[str] = mapped_column(Text, default="")
    detail_path: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(32), default="active")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class PipelineCardRow(Base):
    """Cards do Pipeline Kanban (colunas canônicas)."""

    __tablename__ = "bidding_pipeline"

    control_number: Mapped[str] = mapped_column(String(128), primary_key=True)
    stage: Mapped[str] = mapped_column(String(64), default=DEFAULT_PIPELINE_STAGE)
    agency_name: Mapped[str] = mapped_column(String(512), default="")
    uf: Mapped[str] = mapped_column(String(8), default="")
    municipality: Mapped[str] = mapped_column(String(256), default="")
    estimated_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    executive_summary: Mapped[str] = mapped_column(Text, default="")
    detail_path: Mapped[str] = mapped_column(String(512), default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    position: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class EditalDossierRow(Base):
    """Dossiê do Copiloto: PDF TR + itens + arbitragem (evita PNCP síncrono)."""

    __tablename__ = "edital_dossiers"

    control_number: Mapped[str] = mapped_column(String(128), primary_key=True)
    pdf_text: Mapped[str] = mapped_column(Text, default="")
    pdf_attachment_title: Mapped[str] = mapped_column(String(512), default="")
    pdf_analyzed: Mapped[str] = mapped_column(String(8), default="0")
    pdf_error: Mapped[str] = mapped_column(Text, default="")
    official_items_json: Mapped[str] = mapped_column(Text, default="[]")
    arbitration_json: Mapped[str] = mapped_column(Text, default="{}")
    audit_json: Mapped[str] = mapped_column(Text, default="{}")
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


def cache_ttl_days(raw: str | None = None) -> int:
    """TTL em dias para purge de avisos órfãos (`APEX_CACHE_TTL_DAYS`, default 30)."""
    text_value = (raw if raw is not None else os.getenv(CACHE_TTL_DAYS_ENV) or "").strip()
    if not text_value:
        return DEFAULT_CACHE_TTL_DAYS
    try:
        days = int(text_value)
    except ValueError:
        LOGGER.warning("db_cache.invalid_ttl value=%s using_default=%s", text_value, DEFAULT_CACHE_TTL_DAYS)
        return DEFAULT_CACHE_TTL_DAYS
    return max(1, days)


def _sqlite_url(path: Path) -> str:
    return f"sqlite:///{path}"


def _enable_sqlite_wal(dbapi_conn: Any, _connection_record: Any) -> None:
    """WAL reduz risco de corrupção sob cron + dashboard concorrentes."""
    try:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()
    except Exception:  # pragma: no cover - best effort
        LOGGER.debug("db_cache.wal_pragma_failed", exc_info=True)


def get_engine(db_path: str | Path | None = None) -> Engine:
    """Engine SQLite thread-safe (check_same_thread=False) com create_all + WAL."""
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
            event.listen(engine, "connect", _enable_sqlite_wal)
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


def _meta_dumps(meta: dict[str, Any] | None) -> str:
    if not meta:
        return "{}"
    try:
        return json.dumps(meta, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "{}"


def _meta_loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _optional_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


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

    def save_edital_dossier(
        self,
        control_number: str,
        *,
        pdf_text: str = "",
        pdf_attachment_title: str = "",
        pdf_analyzed: bool = False,
        pdf_error: str | None = None,
        official_items: list[dict[str, Any]] | None = None,
        arbitration: dict[str, Any] | None = None,
        audit: dict[str, Any] | None = None,
    ) -> None:
        """Persiste dossiê do Copiloto para auditorias offline/locais."""
        key = (control_number or "").strip()
        if not key:
            return
        now = datetime.now(BRASILIA)
        with self.session() as session:
            row = session.get(EditalDossierRow, key)
            if row is None:
                row = EditalDossierRow(control_number=key)
                session.add(row)
            if pdf_text:
                row.pdf_text = pdf_text
            if pdf_attachment_title:
                row.pdf_attachment_title = pdf_attachment_title
            row.pdf_analyzed = "1" if pdf_analyzed else "0"
            if pdf_error is not None:
                row.pdf_error = pdf_error or ""
            if official_items is not None:
                row.official_items_json = json.dumps(
                    official_items, ensure_ascii=False, default=str
                )
            if arbitration is not None:
                row.arbitration_json = json.dumps(
                    arbitration, ensure_ascii=False, default=str
                )
            if audit is not None:
                row.audit_json = json.dumps(audit, ensure_ascii=False, default=str)
            row.updated_at = now
            session.commit()

    def get_edital_dossier(self, control_number: str) -> dict[str, Any] | None:
        """Lê dossiê local (PDF/itens/arbitragem) sem chamar o PNCP."""
        key = (control_number or "").strip()
        if not key:
            return None
        with self.session() as session:
            row = session.get(EditalDossierRow, key)
            if row is None:
                return None
            try:
                items = json.loads(row.official_items_json or "[]")
            except (TypeError, ValueError):
                items = []
            try:
                arbitration = json.loads(row.arbitration_json or "{}")
            except (TypeError, ValueError):
                arbitration = {}
            try:
                audit = json.loads(row.audit_json or "{}")
            except (TypeError, ValueError):
                audit = {}
            return {
                "control_number": row.control_number,
                "pdf_text": row.pdf_text or "",
                "pdf_attachment_title": row.pdf_attachment_title or "",
                "pdf_analyzed": (row.pdf_analyzed or "0") == "1",
                "pdf_error": row.pdf_error or None,
                "official_items": items if isinstance(items, list) else [],
                "arbitration": arbitration if isinstance(arbitration, dict) else {},
                "audit": audit if isinstance(audit, dict) else {},
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }

    # Alias usado pelo Copiloto.
    def save_grok_audit(self, control_number: str, audit: dict[str, Any]) -> None:
        self.save_edital_dossier(control_number, audit=audit)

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
        ufs: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[BiddingNotice]:
        """Consulta local com filtros leves (UF(s) + LIKE no texto). Filtros finos ficam no dashboard."""
        from sqlalchemy import or_

        with self.session() as session:
            stmt = select(CachedNoticeRow)
            uf_set = _normalize_uf_set(uf=uf, ufs=ufs)
            if uf_set:
                stmt = stmt.where(CachedNoticeRow.uf.in_(sorted(uf_set)))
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

    # —— Favoritas ——

    def list_favorites(self) -> list[dict[str, Any]]:
        with self.session() as session:
            rows = session.scalars(
                select(FavoriteRow).order_by(FavoriteRow.updated_at.desc())
            ).all()
            return [_favorite_to_dict(row) for row in rows]

    def add_favorite(
        self,
        control_number: str,
        *,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        key = (control_number or "").strip()
        if not key:
            return None
        now = datetime.now(BRASILIA)
        payload = _hydrate_funnel_meta(self, key, dict(meta or {}))
        with self.session() as session:
            row = session.get(FavoriteRow, key)
            if row is None:
                row = FavoriteRow(control_number=key, created_at=now)
                session.add(row)
            row.agency_name = str(payload.get("agency_name") or row.agency_name or "")
            row.uf = str(payload.get("uf") or row.uf or "").strip().upper()
            row.municipality = str(payload.get("municipality") or row.municipality or "")
            if "estimated_value" in payload or row.estimated_value is None:
                row.estimated_value = _optional_decimal(payload.get("estimated_value"))
            row.proposal_close_at = str(
                payload.get("proposal_close_at") or row.proposal_close_at or ""
            )
            row.executive_summary = str(
                payload.get("executive_summary") or row.executive_summary or ""
            )
            row.detail_path = str(
                payload.get("detail_path")
                or row.detail_path
                or f"/bidding/{key}"
            )
            row.status = str(payload.get("status") or row.status or "active")
            # Preserve extra keys in meta_json
            existing_meta = _meta_loads(row.meta_json)
            existing_meta.update(
                {
                    k: v
                    for k, v in payload.items()
                    if k
                    not in {
                        "control_number",
                        "agency_name",
                        "uf",
                        "municipality",
                        "estimated_value",
                        "proposal_close_at",
                        "executive_summary",
                        "detail_path",
                        "status",
                    }
                }
            )
            row.meta_json = _meta_dumps(existing_meta)
            row.updated_at = now
            session.commit()
            return _favorite_to_dict(row)

    def remove_favorite(self, control_number: str) -> bool:
        key = (control_number or "").strip()
        if not key:
            return False
        with self.session() as session:
            row = session.get(FavoriteRow, key)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def clear_favorites(self) -> int:
        with self.session() as session:
            count = int(session.scalar(select(func.count()).select_from(FavoriteRow)) or 0)
            session.execute(delete(FavoriteRow))
            session.commit()
            return count

    def is_favorite(self, control_number: str) -> bool:
        key = (control_number or "").strip()
        if not key:
            return False
        with self.session() as session:
            return session.get(FavoriteRow, key) is not None

    def migrate_favorites(self, items: Sequence[dict[str, Any]]) -> int:
        """Upsert em lote (migração one-shot do localStorage)."""
        written = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            control = str(item.get("control_number") or "").strip()
            if not control:
                continue
            if self.add_favorite(control, meta=item):
                written += 1
        return written

    # —— Pipeline Kanban ——

    def list_pipeline(self) -> dict[str, dict[str, Any]]:
        with self.session() as session:
            rows = session.scalars(
                select(PipelineCardRow).order_by(
                    PipelineCardRow.stage.asc(),
                    PipelineCardRow.position.asc(),
                    PipelineCardRow.updated_at.desc(),
                )
            ).all()
            return {row.control_number: _pipeline_to_dict(row) for row in rows}

    def upsert_pipeline_card(
        self,
        control_number: str,
        *,
        stage: str = DEFAULT_PIPELINE_STAGE,
        meta: dict[str, Any] | None = None,
        position: int | None = None,
    ) -> dict[str, Any] | None:
        key = (control_number or "").strip()
        if not key:
            return None
        canonical = normalize_pipeline_stage(stage)
        now = datetime.now(BRASILIA)
        payload = _hydrate_funnel_meta(self, key, dict(meta or {}))
        with self.session() as session:
            row = session.get(PipelineCardRow, key)
            if row is None:
                row = PipelineCardRow(control_number=key)
                session.add(row)
            row.stage = canonical
            row.agency_name = str(payload.get("agency_name") or row.agency_name or "")
            row.uf = str(payload.get("uf") or row.uf or "").strip().upper()
            row.municipality = str(payload.get("municipality") or row.municipality or "")
            if "estimated_value" in payload or row.estimated_value is None:
                row.estimated_value = _optional_decimal(payload.get("estimated_value"))
            row.executive_summary = str(
                payload.get("executive_summary")
                or payload.get("object_preview")
                or row.executive_summary
                or ""
            )
            row.detail_path = str(
                payload.get("detail_path")
                or row.detail_path
                or f"/bidding/{key}"
            )
            existing_meta = _meta_loads(row.meta_json)
            if payload.get("proposal_close_at"):
                existing_meta["proposal_close_at"] = payload.get("proposal_close_at")
            if payload.get("object_preview"):
                existing_meta["object_preview"] = payload.get("object_preview")
            existing_meta.update(
                {
                    k: v
                    for k, v in payload.items()
                    if k
                    not in {
                        "control_number",
                        "stage",
                        "agency_name",
                        "uf",
                        "municipality",
                        "estimated_value",
                        "executive_summary",
                        "object_preview",
                        "detail_path",
                        "position",
                    }
                }
            )
            row.meta_json = _meta_dumps(existing_meta)
            if position is not None:
                row.position = int(position)
            row.updated_at = now
            session.commit()
            return _pipeline_to_dict(row)

    def move_pipeline_card(
        self,
        control_number: str,
        stage: str,
        *,
        position: int | None = None,
    ) -> dict[str, Any] | None:
        key = (control_number or "").strip()
        if not key:
            return None
        with self.session() as session:
            row = session.get(PipelineCardRow, key)
            if row is None:
                return None
            row.stage = normalize_pipeline_stage(stage)
            if position is not None:
                row.position = int(position)
            row.updated_at = datetime.now(BRASILIA)
            session.commit()
            return _pipeline_to_dict(row)

    def remove_pipeline_card(self, control_number: str) -> bool:
        key = (control_number or "").strip()
        if not key:
            return False
        with self.session() as session:
            row = session.get(PipelineCardRow, key)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def migrate_pipeline(self, cards: dict[str, Any] | Sequence[dict[str, Any]]) -> int:
        """Upsert em lote a partir do mapa localStorage (control → entry)."""
        entries: list[dict[str, Any]]
        if isinstance(cards, dict):
            entries = []
            for key, value in cards.items():
                if isinstance(value, dict):
                    entry = dict(value)
                    entry.setdefault("control_number", key)
                    entries.append(entry)
                else:
                    entries.append({"control_number": key, "stage": DEFAULT_PIPELINE_STAGE})
        else:
            entries = [item for item in cards if isinstance(item, dict)]
        written = 0
        for entry in entries:
            control = str(entry.get("control_number") or "").strip()
            if not control:
                continue
            stage = str(entry.get("stage") or DEFAULT_PIPELINE_STAGE)
            if self.upsert_pipeline_card(control, stage=stage, meta=entry):
                written += 1
        return written

    def protected_control_numbers(self) -> set[str]:
        """Controles em Favoritas ou Pipeline — nunca purgados pelo TTL."""
        with self.session() as session:
            favs = set(session.scalars(select(FavoriteRow.control_number)).all())
            pipes = set(session.scalars(select(PipelineCardRow.control_number)).all())
            return {str(c).strip() for c in (favs | pipes) if str(c).strip()}

    def purge_expired_notices(
        self,
        *,
        ttl_days: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Remove avisos com `updated_at` mais antigo que TTL, exceto favoritos/pipeline.

        Retorna contagens: scanned, protected, deleted.
        """
        days = cache_ttl_days(None if ttl_days is None else str(ttl_days))
        if ttl_days is not None:
            days = max(1, int(ttl_days))
        current = now or datetime.now(BRASILIA)
        if current.tzinfo is None:
            current = current.replace(tzinfo=BRASILIA)
        cutoff = current - timedelta(days=days)
        protected = self.protected_control_numbers()
        deleted = 0
        scanned = 0
        with self.session() as session:
            rows = list(session.scalars(select(CachedNoticeRow)).all())
            scanned = len(rows)
            for row in rows:
                updated = row.updated_at
                if updated is None:
                    continue
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=BRASILIA)
                if updated >= cutoff:
                    continue
                if row.control_number in protected:
                    continue
                session.delete(row)
                deleted += 1
            session.commit()
        LOGGER.info(
            "db_cache.purge ttl_days=%s scanned=%s protected=%s deleted=%s cutoff=%s",
            days,
            scanned,
            len(protected),
            deleted,
            cutoff.isoformat(),
        )
        return {
            "ttl_days": days,
            "scanned": scanned,
            "protected": len(protected),
            "deleted": deleted,
        }

    def overview(
        self,
        *,
        today: datetime | None = None,
        interests: Sequence[str] | None = None,
        max_value: Decimal | float | int | str | None = None,
        uf: str | None = None,
    ) -> dict:
        """KPIs agregados do cache SQLite para o Dashboard home.

        Retorna counts, UFs distintas, soma de valor estimado, últimos sync e
        destaques filtrados pelos interesses (chips), teto de capital e UF
        sticky do home quando informados.
        """
        from src.modules.bidding.filters import fold_text, is_active

        now = today or datetime.now(BRASILIA)
        day = now.date() if hasattr(now, "date") else now
        interest_keys = _normalize_interest_keys(interests)
        cap = _optional_overview_max(max_value)
        uf_code = (uf or "").strip().upper()
        if uf_code in {"BR", "BRASIL", "ALL", "*"}:
            uf_code = ""
        with self.session() as session:
            rows = list(session.scalars(select(CachedNoticeRow)).all())
            last_sync = session.scalar(select(func.max(CachedNoticeRow.updated_at)))
            favorites_count = int(
                session.scalar(select(func.count()).select_from(FavoriteRow)) or 0
            )
            pipeline_rows = list(session.scalars(select(PipelineCardRow)).all())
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
        if uf_code:
            active = [
                n
                for n in active
                if (n.uf or "").strip().upper() == uf_code
            ]
        relevant = [
            n for n in active if _notice_within_capital(n, cap)
        ]
        total = sum(
            (n.estimated_value for n in notices if n.estimated_value is not None),
            Decimal("0"),
        )
        active_total = sum(
            (n.estimated_value for n in relevant if n.estimated_value is not None),
            Decimal("0"),
        )
        tomorrow = day + timedelta(days=1)
        closing_today = 0
        closing_tomorrow = 0
        for notice in relevant:
            close = notice.proposal_close_at
            if close is None:
                continue
            close_day = close.date() if hasattr(close, "date") else close
            if close_day == day:
                closing_today += 1
            elif close_day == tomorrow:
                closing_tomorrow += 1

        pipeline_count = len(pipeline_rows)
        propostas_pendentes = 0
        for row in pipeline_rows:
            stage = normalize_pipeline_stage(row.stage)
            if stage == "proposta_enviada":
                propostas_pendentes += 1

        # Destaques: preferir matches dos interesses; senão top valor (c/ teto).
        pool = relevant
        if interest_keys:
            matched = [
                n
                for n in relevant
                if _notice_matches_interests(n, interest_keys, fold_text)
            ]
            if matched:
                pool = matched
        ranked = sorted(
            pool,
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
                "executive_summary": (n.object_text or "")[:120],
                "detail_path": f"/bidding/{n.control_number}",
                "interest_matched": bool(
                    interest_keys
                    and _notice_matches_interests(n, interest_keys, fold_text)
                ),
            }
            for n in ranked
        ]
        return {
            "total_count": len(notices),
            "active_count": len(active),
            "relevant_active_count": len(relevant),
            "uf_count": len(ufs),
            "municipality_count": len(municipalities),
            "available_ufs": ufs,
            "available_municipalities": municipalities,
            "estimated_pipeline_value": f"{total:.2f}" if notices else "0.00",
            "active_pipeline_value": f"{active_total:.2f}" if relevant else "0.00",
            "last_sync": last_sync.isoformat() if last_sync else None,
            "highlights": highlights,
            "favorites_count": favorites_count,
            "pipeline_count": pipeline_count,
            "closing_today_count": closing_today,
            "closing_tomorrow_count": closing_tomorrow,
            "propostas_pendentes_count": propostas_pendentes,
            "interests": list(interest_keys),
            "max_value": f"{cap:.2f}" if cap is not None else None,
            "uf": uf_code or None,
            "cache_ttl_days": cache_ttl_days(),
        }


def _normalize_uf_set(
    *,
    uf: str = "",
    ufs: Sequence[str] | None = None,
) -> set[str]:
    """Conjunto de UFs para filtro SQL; vazio = sem filtro (nacional)."""
    collected: list[str] = []
    if ufs:
        collected.extend(str(part or "") for part in ufs)
    if uf:
        collected.extend(part.strip() for part in str(uf).replace(";", ",").split(","))
    result: set[str] = set()
    for part in collected:
        code = part.strip().upper()
        if not code or code in ("ALL", "*", "BR", "BRASIL", "NATIONAL"):
            continue
        result.add(code)
    return result


def _optional_overview_max(
    raw: Decimal | float | int | str | None,
) -> Decimal | None:
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(str(raw).strip().replace(",", "."))
    except Exception:
        return None
    if value <= 0:
        return None
    return value


def _notice_within_capital(notice: Any, cap: Decimal | None) -> bool:
    if cap is None:
        return True
    value = getattr(notice, "estimated_value", None)
    if value is None:
        return False
    try:
        return Decimal(str(value)) <= cap
    except Exception:
        return False


def _normalize_interest_keys(raw: Sequence[str] | None) -> tuple[str, ...]:
    """Normaliza chaves de interesse (chips) para o conjunto conhecido."""
    if not raw:
        return ()
    seen: list[str] = []
    for part in raw:
        key = str(part or "").strip().casefold()
        if not key:
            continue
        if key not in INTEREST_CATEGORY_KEYWORDS:
            continue
        if key not in seen:
            seen.append(key)
    return tuple(seen)


def _notice_matches_interests(
    notice: BiddingNotice,
    interest_keys: Sequence[str],
    fold_text,
) -> bool:
    if not interest_keys:
        return True
    hay = fold_text(
        " ".join(
            part
            for part in (
                notice.object_text or "",
                notice.complementary_info or "",
                notice.agency_name or "",
            )
            if part
        )
    )
    for key in interest_keys:
        synonyms = INTEREST_CATEGORY_KEYWORDS.get(key) or (key,)
        for syn in synonyms:
            needle = fold_text(syn).strip()
            if needle and needle in hay:
                return True
    return False


def _hydrate_funnel_meta(
    cache: "BiddingDbCache",
    control: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Preenche campos PNCP vazios a partir do aviso em cache (sem hit remoto)."""
    merged = dict(payload)
    notice = cache.get_by_control(control)
    if notice is None:
        return merged

    def _blank(value: Any) -> bool:
        if value is None:
            return True
        if isinstance(value, str) and not value.strip():
            return True
        return False

    object_preview = (notice.object_text or "").strip()
    if _blank(merged.get("executive_summary")) and object_preview:
        merged["executive_summary"] = object_preview[:160]
    if _blank(merged.get("object_preview")) and object_preview:
        merged["object_preview"] = object_preview[:160]
    if _blank(merged.get("agency_name")) and notice.agency_name:
        merged["agency_name"] = notice.agency_name
    if _blank(merged.get("uf")) and notice.uf:
        merged["uf"] = (notice.uf or "").strip().upper()
    if _blank(merged.get("municipality")) and notice.municipality:
        merged["municipality"] = notice.municipality
    if merged.get("estimated_value") is None and notice.estimated_value is not None:
        merged["estimated_value"] = f"{notice.estimated_value:.2f}"
    if _blank(merged.get("proposal_close_at")) and notice.proposal_close_at:
        merged["proposal_close_at"] = notice.proposal_close_at.isoformat()
    if _blank(merged.get("detail_path")):
        merged["detail_path"] = f"/bidding/{control}"
    if _blank(merged.get("status")) and notice.status_name:
        merged["status"] = "active"
    return merged


def _favorite_to_dict(row: FavoriteRow) -> dict[str, Any]:
    meta = _meta_loads(row.meta_json)
    value = row.estimated_value
    return {
        "control_number": row.control_number,
        "agency_name": row.agency_name or "",
        "uf": row.uf or "",
        "municipality": row.municipality or "",
        "estimated_value": f"{value:.2f}" if value is not None else None,
        "proposal_close_at": row.proposal_close_at or "",
        "executive_summary": row.executive_summary or "",
        "detail_path": row.detail_path or f"/bidding/{row.control_number}",
        "status": row.status or "active",
        "low_logistics_cost": bool(meta.get("low_logistics_cost")),
        "logistics_badge": str(meta.get("logistics_badge") or ""),
        "distance_km": meta.get("distance_km"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        **{
            k: v
            for k, v in meta.items()
            if k
            not in {
                "low_logistics_cost",
                "logistics_badge",
                "distance_km",
            }
        },
    }


def _pipeline_to_dict(row: PipelineCardRow) -> dict[str, Any]:
    meta = _meta_loads(row.meta_json)
    value = row.estimated_value
    stage = normalize_pipeline_stage(row.stage)
    return {
        "control_number": row.control_number,
        "stage": stage if stage in PIPELINE_STAGES else DEFAULT_PIPELINE_STAGE,
        "agency_name": row.agency_name or "",
        "uf": row.uf or "",
        "municipality": row.municipality or "",
        "estimated_value": f"{value:.2f}" if value is not None else None,
        "executive_summary": row.executive_summary or "",
        "object_preview": str(meta.get("object_preview") or row.executive_summary or ""),
        "proposal_close_at": str(meta.get("proposal_close_at") or ""),
        "detail_path": row.detail_path or f"/bidding/{row.control_number}",
        "position": int(row.position or 0),
        "low_logistics_cost": bool(meta.get("low_logistics_cost")),
        "logistics_badge": str(meta.get("logistics_badge") or ""),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        **{
            k: v
            for k, v in meta.items()
            if k
            not in {
                "low_logistics_cost",
                "logistics_badge",
                "object_preview",
                "proposal_close_at",
            }
        },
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
