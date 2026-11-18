"""Habilitação, prazos, CSV, proposta e status da sincronização.

Tudo fica no mesmo SQLite do perfil ativo. Ainda há um perfil corrente;
as tabelas já carregam ``profile_id`` para uma versão pública depois.
"""

from __future__ import annotations

import csv
import io
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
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
_UPLOAD_BYTES = 8 * 1024 * 1024
_UPLOAD_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def compliance_storage_dir() -> Path:
    raw = os.environ.get("APEX_COMPLIANCE_DIR", "var/compliance")
    return Path(raw)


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
        if str(payload.get("file_ref") or "").strip():
            row.file_ref = str(payload.get("file_ref") or "").strip()[:512]
        row.notes = str(payload.get("notes") or row.notes or "").strip()
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
    saved = next(item for item in list_compliance(db_path) if item["code"] == code)
    return saved


def store_compliance_file(
    code: str,
    filename: str,
    content: bytes,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Grava o arquivo de habilitação em disco e aponta o checklist para ele."""
    known = {row["code"] for row in REQUIRED_DOCS}
    if code not in known:
        raise ValueError("documento desconhecido.")
    if not content:
        raise ValueError("arquivo vazio.")
    if len(content) > _UPLOAD_BYTES:
        raise ValueError("arquivo maior que 8 MB.")
    suffix = Path(filename or "").suffix.lower()
    if suffix not in _UPLOAD_TYPES:
        raise ValueError("envie PDF, PNG, JPG ou WEBP.")
    if not _matches_type(suffix, content):
        raise ValueError("o conteúdo não corresponde ao tipo do arquivo.")
    profile = load_active_profile(db_path)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name)[:80] or f"arquivo{suffix}"
    folder = (compliance_storage_dir() / str(profile["id"])).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    target = (folder / f"{code}-{safe}").resolve()
    if folder not in target.parents:
        raise ValueError("caminho de arquivo inválido.")
    target.write_bytes(content)
    relative = str(target.relative_to(compliance_storage_dir().resolve()))
    with _db(db_path) as session:
        row = (
            session.query(ComplianceDocRow)
            .filter_by(profile_id=int(profile["id"]), doc_code=code)
            .one_or_none()
        )
        if row is None:
            row = ComplianceDocRow(profile_id=int(profile["id"]), doc_code=code)
            session.add(row)
        row.file_ref = relative
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
    saved = next(item for item in list_compliance(db_path) if item["code"] == code)
    saved["download_path"] = f"/api/compliance/file?code={code}"
    return saved


def compliance_file_path(code: str, db_path: str | None = None) -> tuple[Path, str] | None:
    """Caminho local do arquivo, só se estiver dentro da pasta de habilitação."""
    known = {row["code"] for row in REQUIRED_DOCS}
    if code not in known:
        return None
    profile = load_active_profile(db_path)
    with _db(db_path) as session:
        row = (
            session.query(ComplianceDocRow)
            .filter_by(profile_id=int(profile["id"]), doc_code=code)
            .one_or_none()
        )
        stored = (row.file_ref if row else "") or ""
    if not stored or ".." in stored:
        return None
    root = compliance_storage_dir().resolve()
    path = (root / stored).resolve()
    if root not in path.parents or not path.is_file():
        return None
    content_type = _UPLOAD_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return path, content_type


def _matches_type(suffix: str, content: bytes) -> bool:
    if suffix == ".pdf":
        return content.startswith(b"%PDF")
    if suffix == ".png":
        return content.startswith(b"\x89PNG")
    if suffix in {".jpg", ".jpeg"}:
        return content.startswith(b"\xff\xd8")
    if suffix == ".webp":
        return content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    return False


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


def _brl(value: object) -> str:
    try:
        number = Decimal(str(value))
    except Exception:
        return "—"
    text = f"{number:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {text}"


def _proposal_items(cache: BiddingDbCache, control: str) -> dict[int, dict[str, Any]]:
    dossier = cache.get_edital_dossier(control) or {}
    found: dict[int, dict[str, Any]] = {}
    for row in dossier.get("official_items") or []:
        if not isinstance(row, dict):
            continue
        try:
            number = int(row.get("item_number") or 0)
        except (TypeError, ValueError):
            number = 0
        if number > 0:
            found[number] = row
    return found


def render_proposal_html(control_number: str, db_path: str | None = None) -> str:
    """Proposta comercial imprimível. O navegador salva o PDF."""
    from src.modules.bidding.dashboard import get_indexed_notice

    key = (control_number or "").strip()
    cache = BiddingDbCache(db_path) if db_path else BiddingDbCache()
    notice = cache.get_by_control(key) or get_indexed_notice(key)
    profile = load_active_profile(db_path)
    quotes = best_quotes_for_margin(key, db_path=db_path)
    official = _proposal_items(cache, key)
    object_text = getattr(notice, "object_text", "") if notice else ""
    agency = getattr(notice, "agency_name", "") if notice else ""
    city = profile.get("city") or ""
    uf = profile.get("uf") or ""
    today = datetime.now(BRASILIA).strftime("%d/%m/%Y")
    rows_html: list[str] = []
    total = Decimal("0")
    priced = 0
    for quote in quotes:
        number = int(quote.get("item_number") or 0)
        item = official.get(number) or {}
        description = str(item.get("description") or item.get("short_label") or "Item do edital")
        description = description.split("\n", 1)[0][:140]
        try:
            qty = Decimal(str(item.get("quantity") or "0"))
        except Exception:
            qty = Decimal("0")
        unit = Decimal(str(quote.get("unit_cost") or "0"))
        freight = Decimal(str(quote.get("freight") or "0"))
        if qty > 0:
            line = (unit * qty + freight).quantize(Decimal("0.01"))
            total += line
            priced += 1
            qty_label = f"{qty.normalize():f}"
            line_label = _brl(line)
        else:
            qty_label = "a confirmar"
            line_label = "—"
        rows_html.append(
            "<tr>"
            f"<td>{number}</td>"
            f"<td>{_esc(description)}</td>"
            f"<td>{_esc(qty_label)}</td>"
            f"<td>{_esc(quote.get('supplier_name'))}</td>"
            f"<td>{_brl(unit)}</td>"
            f"<td>{_brl(freight)}</td>"
            f"<td>{line_label}</td>"
            "</tr>"
        )
    if not rows_html:
        rows_html.append(
            "<tr><td colspan='7'>Nenhuma cotação escolhida para esta proposta.</td></tr>"
        )
    tax_line = (
        f"DAS mensal de {_brl(profile.get('das_monthly'))}. Esse valor é da empresa no mês e não entra neste preço."
        if str(profile.get("tax_regime") or "mei") == "mei"
        else f"Imposto estimado de {_esc(profile.get('tax_percent'))}% sobre o faturamento."
    )
    total_label = _brl(total) if priced else "—"
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Proposta { _esc(key) }</title>
<style>
body {{ font-family: "IBM Plex Sans", Georgia, sans-serif; color: #14202b; margin: 0; background: #eef2f5; }}
.sheet {{ max-width: 820px; margin: 24px auto; background: #fff; padding: 40px 44px 56px; }}
.kicker {{ letter-spacing: 0.08em; text-transform: uppercase; font-size: 12px; color: #3d4a57; margin: 0; }}
h1 {{ font-size: 28px; margin: 6px 0 4px; }}
.meta {{ color: #3d4a57; margin: 0 0 24px; }}
.block {{ margin: 18px 0; line-height: 1.45; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 8px; }}
th, td {{ border-bottom: 1px solid #d5dee6; text-align: left; padding: 8px 6px; vertical-align: top; font-size: 14px; }}
th {{ font-size: 11px; letter-spacing: 0.04em; text-transform: uppercase; color: #3d4a57; }}
.total {{ margin-top: 16px; font-size: 18px; }}
.sign {{ margin-top: 48px; }}
.sign .line {{ margin-top: 36px; width: 280px; border-top: 1px solid #14202b; padding-top: 6px; }}
.noprint {{ margin-bottom: 16px; }}
button {{ background: #0b5f4b; color: #fff; border: 0; border-radius: 8px; padding: 8px 14px; font-weight: 650; }}
@media print {{
  body {{ background: #fff; }}
  .sheet {{ margin: 0; max-width: none; }}
  .noprint {{ display: none; }}
}}
</style></head><body>
<div class="sheet">
<p class="noprint"><button onclick="print()">Imprimir / salvar PDF</button></p>
<p class="kicker">Proposta comercial</p>
<h1>{_esc(profile.get("display_name") or "Empresa")}</h1>
<p class="meta">{_esc(city)}/{_esc(uf)} · {_esc(profile.get("legal_form") or profile.get("tax_regime") or "")}<br>{_esc(city)}, {today}</p>
<div class="block">
<p>À<br><strong>{_esc(agency or "Órgão licitante")}</strong></p>
<p>Referência: edital {_esc(key)}</p>
<p>{_esc(object_text)}</p>
<p>Segue o custo dos itens com a melhor cotação de fornecedor já registrada. O preço de venda ao órgão será definido na sessão.</p>
</div>
<table>
<thead><tr><th>Item</th><th>Descrição</th><th>Qtd</th><th>Fornecedor</th><th>Custo unitário</th><th>Frete</th><th>Custo da linha</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody>
</table>
<p class="total">Custo total cotado: <strong>{total_label}</strong></p>
<p>{tax_line}</p>
<div class="sign">
<p>Atenciosamente,</p>
<p class="line">{_esc(profile.get("display_name") or "Empresa")}<br>{_esc(city)}/{_esc(uf)}</p>
</div>
</div>
</body></html>"""


def _esc(value: object) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
