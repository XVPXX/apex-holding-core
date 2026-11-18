"""Habilitação, prazos, CSV, proposta e status da sincronização.

Tudo fica no mesmo SQLite do perfil ativo. Ainda há um perfil corrente;
as tabelas já carregam ``profile_id`` para uma versão pública depois.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.modules.bidding.company_profile import (
    _session,
    best_quotes_for_margin,
    load_active_profile,
)
from src.modules.bidding.db_cache import BRASILIA, Base, BiddingDbCache

REQUIRED_DOCS: tuple[dict[str, str], ...] = (
    {"code": "cnd_federal", "label": "CND federal (RFB/PGFN)"},
    {"code": "cnd_estadual", "label": "CND estadual"},
    {"code": "cnd_municipal", "label": "CND municipal"},
    {"code": "fgts", "label": "CRF FGTS"},
    {"code": "cndt", "label": "CNDT trabalhista"},
    {"code": "ccmei", "label": "CCMEI"},
    {"code": "contrato_social", "label": "Contrato social / CCMEI"},
)

WARN_WITHIN_DAYS = 15


class ComplianceDocRow(Base):
    __tablename__ = "compliance_docs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(Integer, default=1)
    doc_code: Mapped[str] = mapped_column(String(64), default="")
    expires_on: Mapped[str] = mapped_column(String(16), default="")
    file_ref: Mapped[str] = mapped_column(String(512), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class SyncStatusRow(Base):
    __tablename__ = "pncp_sync_status"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    finished_at: Mapped[str] = mapped_column(String(40), default="")
    ok: Mapped[int] = mapped_column(Integer, default=0)
    upserted: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")


def _db(db_path: str | None = None) -> Session:
    return _session(db_path)


def compliance_catalog() -> list[dict[str, str]]:
    return [dict(row) for row in REQUIRED_DOCS]


def list_compliance(db_path: str | None = None) -> list[dict[str, Any]]:
    profile = load_active_profile(db_path)
    with _db(db_path) as session:
        rows = (
            session.query(ComplianceDocRow)
            .filter_by(profile_id=int(profile["id"]))
            .all()
        )
        stored = {row.doc_code: row for row in rows}
    today = datetime.now(BRASILIA).date()
    items = []
    for spec in REQUIRED_DOCS:
        row = stored.get(spec["code"])
        expires = (row.expires_on if row else "") or ""
        status = _expiry_status(expires, today)
        items.append(
            {
                "code": spec["code"],
                "label": spec["label"],
                "expires_on": expires,
                "file_ref": (row.file_ref if row else "") or "",
                "notes": (row.notes if row else "") or "",
                "status": status,
            }
        )
    return items


def save_compliance(payload: dict[str, Any], db_path: str | None = None) -> dict[str, Any]:
    code = str(payload.get("code") or payload.get("doc_code") or "").strip()
    known = {row["code"] for row in REQUIRED_DOCS}
    if code not in known:
        raise ValueError("documento desconhecido.")
    profile = load_active_profile(db_path)
    with _db(db_path) as session:
        row = (
            session.query(ComplianceDocRow)
            .filter_by(profile_id=int(profile["id"]), doc_code=code)
            .one_or_none()
        )
        if row is None:
            row = ComplianceDocRow(profile_id=int(profile["id"]), doc_code=code)
            session.add(row)
        row.expires_on = str(payload.get("expires_on") or "").strip()[:16]
        row.file_ref = str(payload.get("file_ref") or "").strip()[:512]
        row.notes = str(payload.get("notes") or "").strip()
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
    saved = next(item for item in list_compliance(db_path) if item["code"] == code)
    return saved


def compliance_warnings(db_path: str | None = None) -> list[dict[str, Any]]:
    return [
        item
        for item in list_compliance(db_path)
        if item["status"] in {"expired", "missing", "soon"}
    ]


def notice_doc_block(db_path: str | None = None) -> dict[str, Any]:
    """Sinal no edital: algum documento obrigatório está vencido ou ausente."""
    items = list_compliance(db_path)
    expired = [item["label"] for item in items if item["status"] == "expired"]
    missing = [item["label"] for item in items if item["status"] == "missing"]
    return {
        "blocked": bool(expired),
        "expired": expired,
        "missing": missing,
    }


def _expiry_status(raw: str, today: date) -> str:
    text = (raw or "").strip()
    if not text:
        return "missing"
    parsed = _parse_date(text)
    if parsed is None:
        return "missing"
    if parsed < today:
        return "expired"
    if parsed <= today + timedelta(days=WARN_WITHIN_DAYS):
        return "soon"
    return "ok"


def _parse_date(raw: str) -> date | None:
    text = raw.strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def deadline_warnings(db_path: str | None = None) -> list[dict[str, Any]]:
    """Prazos gravados no meta do pipeline que vencem em até 7 dias."""
    cards = BiddingDbCache(db_path).list_pipeline() if db_path else BiddingDbCache().list_pipeline()
    today = datetime.now(BRASILIA).date()
    fields = (
        ("proposal_deadline", "Prazo de proposta"),
        ("session_date", "Sessão"),
        ("delivery_deadline", "Entrega"),
        ("expected_payment", "Pagamento previsto"),
    )
    warnings: list[dict[str, Any]] = []
    for control, card in cards.items():
        meta = card if isinstance(card, dict) else {}
        nested = meta.get("meta") if isinstance(meta.get("meta"), dict) else meta
        for key, label in fields:
            raw = str(nested.get(key) or meta.get(key) or "").strip()
            parsed = _parse_date(raw) if raw else None
            if parsed is None:
                continue
            delta = (parsed - today).days
            if delta < 0 or delta <= 7:
                warnings.append(
                    {
                        "control_number": control,
                        "field": key,
                        "label": label,
                        "date": raw,
                        "days": delta,
                        "status": "overdue" if delta < 0 else "soon",
                    }
                )
    return warnings


def record_sync_status(
    *,
    ok: bool,
    upserted: int,
    message: str,
    db_path: str | None = None,
) -> None:
    with _db(db_path) as session:
        row = session.get(SyncStatusRow, 1)
        if row is None:
            row = SyncStatusRow(id=1)
            session.add(row)
        row.finished_at = datetime.now(BRASILIA).isoformat(timespec="seconds")
        row.ok = 1 if ok else 0
        row.upserted = int(upserted)
        row.message = (message or "")[:2000]
        session.commit()


def read_sync_status(db_path: str | None = None) -> dict[str, Any]:
    with _db(db_path) as session:
        row = session.get(SyncStatusRow, 1)
        if row is None:
            return {"ok": None, "finished_at": None, "upserted": 0, "message": "Nenhuma sincronização ainda."}
        return {
            "ok": bool(row.ok),
            "finished_at": row.finished_at or None,
            "upserted": int(row.upserted or 0),
            "message": row.message or "",
        }


def _csv(rows: list[dict[str, Any]], columns: list[str]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: row.get(key, "") for key in columns})
    return buffer.getvalue()


def favorites_csv(db_path: str | None = None) -> str:
    cache = BiddingDbCache(db_path) if db_path else BiddingDbCache()
    rows = cache.list_favorites()
    return _csv(
        rows,
        ["control_number", "agency_name", "uf", "municipality", "estimated_value", "detail_path"],
    )


def pipeline_csv(db_path: str | None = None) -> str:
    cache = BiddingDbCache(db_path) if db_path else BiddingDbCache()
    cards = cache.list_pipeline()
    rows = []
    for control, card in cards.items():
        flat = dict(card)
        flat.setdefault("control_number", control)
        rows.append(flat)
    return _csv(
        rows,
        [
            "control_number",
            "stage",
            "agency_name",
            "uf",
            "municipality",
            "estimated_value",
            "proposal_deadline",
            "session_date",
            "delivery_deadline",
            "expected_payment",
        ],
    )


def render_proposal_html(control_number: str, db_path: str | None = None) -> str:
    """HTML imprimível da proposta comercial (o navegador gera o PDF)."""
    from src.modules.bidding.dashboard import get_indexed_notice

    key = (control_number or "").strip()
    cache = BiddingDbCache(db_path) if db_path else BiddingDbCache()
    notice = cache.get_by_control(key) or get_indexed_notice(key)
    profile = load_active_profile(db_path)
    quotes = best_quotes_for_margin(key, db_path=db_path)
    object_text = getattr(notice, "object_text", "") if notice else ""
    agency = getattr(notice, "agency_name", "") if notice else ""
    value = getattr(notice, "estimated_value", None) if notice else None
    rows = "".join(
        "<tr><td>{item}</td><td>{name}</td><td>R$ {unit}</td><td>R$ {freight}</td></tr>".format(
            item=q["item_number"],
            name=_esc(q["supplier_name"]),
            unit=_esc(q["unit_cost"]),
            freight=_esc(q.get("freight") or "0"),
        )
        for q in quotes
    ) or "<tr><td colspan='4'>Nenhuma cotação escolhida.</td></tr>"
    tax_line = (
        f"DAS mensal R$ {_esc(profile.get('das_monthly'))} (não compõe este preço)."
        if str(profile.get("tax_regime") or "mei") == "mei"
        else f"Alíquota { _esc(profile.get('tax_percent')) }% sobre o faturamento."
    )
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Proposta { _esc(key) }</title>
<style>
body {{ font-family: "IBM Plex Sans", sans-serif; color: #14202b; margin: 32px; }}
h1 {{ font-size: 1.4rem; }} table {{ width: 100%; border-collapse: collapse; }}
th, td {{ border-bottom: 1px solid #c5d0da; text-align: left; padding: 8px; }}
@media print {{ .noprint {{ display: none; }} }}
</style></head><body>
<p class="noprint"><button onclick="print()">Imprimir / salvar PDF</button></p>
<p>Proposta comercial</p>
<h1>{_esc(profile.get("display_name") or "Perfil")}</h1>
<p>{_esc(profile.get("city"))}/{_esc(profile.get("uf"))} · {_esc(profile.get("legal_form") or profile.get("tax_regime"))}</p>
<p>Edital {_esc(key)} · {_esc(agency)}</p>
<p>{_esc(object_text)}</p>
<p>Valor estimado do órgão: {_esc(value)}</p>
<table><thead><tr><th>Item</th><th>Fornecedor</th><th>Custo unitário</th><th>Frete</th></tr></thead>
<tbody>{rows}</tbody></table>
<p>{tax_line}</p>
</body></html>"""


def _esc(value: object) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
