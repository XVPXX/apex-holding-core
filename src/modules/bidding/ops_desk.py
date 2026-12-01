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


def reais_por_extenso(value: object) -> str:
    """Valor em reais por extenso, para a proposta ao órgão."""
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"))
    except Exception:
        return ""
    if number < 0:
        return "valor negativo"
    reais, centavos = divmod(int(number * 100), 100)
    words = _inteiro_por_extenso(reais)
    if reais == 1:
        text = f"{words} real"
    else:
        text = f"{words} reais"
    if centavos:
        cents = _inteiro_por_extenso(centavos)
        unidade = "centavo" if centavos == 1 else "centavos"
        text = f"{text} e {cents} {unidade}"
    return text


def _inteiro_por_extenso(number: int) -> str:
    if number == 0:
        return "zero"
    parts: list[str] = []
    scales = (
        (1_000_000_000, "bilhão", "bilhões"),
        (1_000_000, "milhão", "milhões"),
        (1_000, "mil", "mil"),
    )
    rest = number
    for size, singular, plural in scales:
        count, rest = divmod(rest, size)
        if not count:
            continue
        chunk = _ate_mil(count)
        label = singular if count == 1 else plural
        if size == 1_000 and count == 1:
            parts.append("mil")
        else:
            parts.append(f"{chunk} {label}")
    if rest or not parts:
        parts.append(_ate_mil(rest) if rest else "")
    parts = [part for part in parts if part]
    if len(parts) == 1:
        return parts[0]
    return " e ".join(parts) if parts[-1] and " " not in parts[-1] else ", ".join(parts[:-1]) + " e " + parts[-1]


def _ate_mil(number: int) -> str:
    ones = (
        "",
        "um",
        "dois",
        "três",
        "quatro",
        "cinco",
        "seis",
        "sete",
        "oito",
        "nove",
        "dez",
        "onze",
        "doze",
        "treze",
        "quatorze",
        "quinze",
        "dezesseis",
        "dezessete",
        "dezoito",
        "dezenove",
    )
    tens = ("", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa")
    hundreds = (
        "",
        "cento",
        "duzentos",
        "trezentos",
        "quatrocentos",
        "quinhentos",
        "seiscentos",
        "setecentos",
        "oitocentos",
        "novecentos",
    )
    if number == 0:
        return ""
    if number == 100:
        return "cem"
    hundred, rest = divmod(number, 100)
    bits: list[str] = []
    if hundred:
        bits.append(hundreds[hundred])
    if rest:
        if rest < 20:
            bits.append(ones[rest])
        else:
            ten, unit = divmod(rest, 10)
            bits.append(tens[ten] + (f" e {ones[unit]}" if unit else ""))
    return " e ".join(bits)


def _suggested_sale(unit_cost: Decimal, freight: Decimal, quantity: Decimal, margin_pct: Decimal) -> Decimal:
    qty = quantity if quantity > 0 else Decimal("1")
    landed = unit_cost + (freight / qty)
    return (landed * (Decimal("1") + margin_pct / Decimal("100"))).quantize(Decimal("0.01"))


def _qty_label(quantity: Decimal) -> str:
    if quantity <= 0:
        return "—"
    text = format(quantity.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _notice_bundle(control_number: str, db_path: str | None):
    from src.modules.bidding.company_profile import get_offer_sheet
    from src.modules.bidding.dashboard import get_indexed_notice

    key = (control_number or "").strip()
    cache = BiddingDbCache(db_path) if db_path else BiddingDbCache()
    notice = cache.get_by_control(key) or get_indexed_notice(key)
    profile = load_active_profile(db_path)
    official = _proposal_items(cache, key)
    sheet = get_offer_sheet(key, db_path)
    descriptions = {
        number: str(row.get("description") or "") for number, row in official.items()
    }
    quotes = {
        int(row["item_number"]): row
        for row in best_quotes_for_margin(key, db_path=db_path, descriptions=descriptions)
    }
    return key, cache, notice, profile, official, sheet, quotes


def render_proposal_html(control_number: str, db_path: str | None = None) -> str:
    """Proposta ao órgão. Não inclui fornecedor, custo nem frete pago por nós."""
    key, _cache, notice, profile, official, sheet, quotes = _notice_bundle(
        control_number, db_path
    )
    object_text = getattr(notice, "object_text", "") if notice else ""
    agency = getattr(notice, "agency_name", "") if notice else ""
    modality = getattr(notice, "modality_name", "") if notice else ""
    city = profile.get("city") or ""
    uf = profile.get("uf") or ""
    today = datetime.now(BRASILIA).strftime("%d/%m/%Y")
    validity = int(sheet.get("validity_days") or 60)
    delivery = sheet.get("delivery") or "Conforme o edital."
    payment = sheet.get("payment") or "Conforme o edital."
    address = ", ".join(
        part
        for part in (
            profile.get("address") or "",
            profile.get("neighborhood") or "",
            f"{city}/{uf}" if city or uf else "",
            f"CEP {profile.get('cep')}" if profile.get("cep") else "",
        )
        if part
    )
    contact = " · ".join(
        part
        for part in (profile.get("email") or "", profile.get("phone") or "")
        if part
    )
    rows_html: list[str] = []
    total = Decimal("0")
    numbers = sorted(set(official) | {int(n) for n in (sheet.get("items") or {}) if str(n).isdigit()})
    if not numbers:
        numbers = sorted(int(n) for n in (sheet.get("items") or {}))
    for number in numbers:
        item = official.get(number) or {}
        offer = (sheet.get("items") or {}).get(str(number)) or {}
        full = _plain(item.get("description") or "")
        sentence = _first_sentence(full)
        short = (
            f"{sentence.rstrip('.')} conforme especificações do Termo de Referência."
            if sentence
            else "Conforme especificações do Termo de Referência."
        )
        quote = quotes.get(number) or {}
        brand = _real_brand(offer.get("brand_model")) or _real_brand(quote.get("brand_model")) or "—"
        unit_name = str(item.get("unit_measure") or "UN")
        try:
            qty = Decimal(str(item.get("quantity") or "0"))
        except Exception:
            qty = Decimal("0")
        raw_price = str(offer.get("sale_unit_price") or "").strip()
        if raw_price:
            price = Decimal(raw_price)
            price_label = _brl(price)
            if qty > 0:
                line = (price * qty).quantize(Decimal("0.01"))
                total += line
                line_label = _brl(line)
            else:
                line_label = "—"
        else:
            price_label, line_label = "A definir", "—"
        rows_html.append(
            "<tr>"
            f"<td>{number}</td>"
            f"<td><p class=\"spec-short\">{_esc(short)}</p>"
            + (
                f"<button type=\"button\" class=\"spec-toggle\">Ver texto completo</button>"
                f"<p class=\"spec-full\" hidden>{_esc(full)}</p>"
                if full and full != sentence
                else ""
            )
            + "</td>"
            f"<td>{_esc(brand)}</td>"
            f"<td>{_esc(unit_name)}</td>"
            f"<td>{_esc(_qty_label(qty))}</td>"
            f"<td>{price_label}</td>"
            f"<td>{line_label}</td>"
            "</tr>"
        )
    if not rows_html:
        rows_html.append("<tr><td colspan='7'>Nenhum item lançado nesta proposta.</td></tr>")
    gaps = _proposal_gaps(numbers, quotes, sheet)
    draft = bool(gaps)
    gap_html = "".join(f"<li>{_esc(line)}</li>" for line in gaps)
    banner = (
        f"<div class=\"draft-banner\"><strong>RASCUNHO – não enviar</strong>"
        f"<ul>{gap_html}</ul></div>"
        if draft
        else ""
    )
    watermark = (
        "<div class=\"watermark\" aria-hidden=\"true\"><span>RASCUNHO – não enviar</span></div>"
        if draft
        else ""
    )
    extenso = reais_por_extenso(total) if total > 0 else "valor a definir"
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Proposta comercial {_esc(key)}</title>
<style>
body {{ font-family: "Times New Roman", Georgia, serif; color: #14202b; margin: 0; background: #e8eef2; }}
.sheet {{ max-width: 860px; margin: 24px auto; background: #fff; padding: 36px 42px 56px; }}
.kicker {{ letter-spacing: 0.12em; text-transform: uppercase; font-size: 12px; margin: 0; }}
h1 {{ font-size: 22px; margin: 4px 0 8px; }}
.meta, .block {{ line-height: 1.45; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }}
th, td {{ border: 1px solid #c5d0da; text-align: left; padding: 7px 6px; vertical-align: top; }}
th {{ background: #f4f7f8; font-size: 11px; letter-spacing: 0.04em; text-transform: uppercase; }}
.total {{ margin-top: 14px; font-size: 16px; }}
.sign {{ margin-top: 42px; }}
.sign .line {{ margin-top: 48px; width: 320px; border-top: 1px solid #14202b; padding-top: 6px; }}
.noprint {{ margin-bottom: 16px; }}
button {{ font-family: sans-serif; background: #0b5f4b; color: #fff; border: 0; border-radius: 8px; padding: 8px 14px; }}
.draft-banner {{ background: #fde8e8; color: #7a1212; border: 2px solid #e08a8a; padding: 12px 14px; margin-bottom: 16px; }}
.draft-banner ul {{ margin: 8px 0 0; }}
.watermark {{ position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; pointer-events: none; }}
.watermark span {{ font-size: 64px; font-weight: 800; letter-spacing: 0.04em; color: rgba(176, 28, 28, 0.28); transform: rotate(-18deg); text-align: center; }}
.spec-toggle {{ margin-top: 6px; background: #fff; color: #0b5f4b; border: 1px solid #0b5f4b; }}
.spec-full {{ margin: 8px 0 0; }}
@media print {{
  body {{ background: #fff; }}
  .sheet {{ margin: 0; max-width: none; }}
  .noprint, .spec-toggle, .spec-full {{ display: none !important; }}
  .watermark span {{ color: rgba(176, 28, 28, 0.35); }}
}}
</style></head><body>
{watermark}
<div class="sheet">
<p class="noprint"><button onclick="print()">Imprimir / salvar PDF</button></p>
{banner}
<p class="kicker">Proposta comercial</p>
<h1>{_esc(profile.get("display_name") or "Empresa")}</h1>
<p class="meta">CNPJ {_esc(profile.get("cnpj") or "—")}<br>
{_esc(address)}<br>
{_esc(contact)}</p>
<p>{_esc(city)}/{_esc(uf)}, {today}</p>
<div class="block">
<p>À<br><strong>{_esc(agency or "Órgão licitante")}</strong></p>
<p>Ref.: {_esc(modality or "Licitação")} — controle PNCP {_esc(key)}</p>
<p><strong>Objeto.</strong> {_esc(object_text)}</p>
<p>Apresentamos nossa proposta de preços para o objeto acima.</p>
</div>
<table>
<thead><tr><th>Item</th><th>Descrição</th><th>Marca / modelo</th><th>Unidade</th><th>Qtd.</th><th>Preço unitário</th><th>Total</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody>
</table>
<p class="total">Valor total da proposta: <strong>{_brl(total) if total else "A definir"}</strong><br>
({_esc(extenso)}).</p>
<p>Validade desta proposta: {validity} dias.</p>
<p>Prazo de entrega: {_esc(delivery)}</p>
<p>Condições de pagamento: {_esc(payment)}</p>
<p>Declaramos que nos preços propostos estão incluídos todos os tributos, encargos, frete e demais despesas necessárias ao cumprimento do objeto.</p>
<div class="sign">
<p>Atenciosamente,</p>
<p class="line">{_esc(profile.get("responsible") or profile.get("display_name") or "")}<br>
{_esc(profile.get("display_name") or "")}<br>CNPJ {_esc(profile.get("cnpj") or "")}</p>
</div>
</div>
<script>
document.querySelectorAll(".spec-toggle").forEach((button) => {{
  button.addEventListener("click", () => {{
    const full = button.parentElement.querySelector(".spec-full");
    if (!full) return;
    full.hidden = !full.hidden;
    button.textContent = full.hidden ? "Ver texto completo" : "Ocultar texto completo";
  }});
}});
</script>
</body></html>"""


def render_cost_sheet_html(control_number: str, db_path: str | None = None) -> str:
    """Planilha interna. Não entra na proposta enviada ao órgão."""
    key, _cache, notice, profile, official, sheet, quotes = _notice_bundle(
        control_number, db_path
    )
    margin_pct = Decimal(str(profile.get("offer_margin_pct") or "20"))
    rows: list[str] = []
    numbers = sorted(set(official) | set(quotes))
    for number in numbers:
        item = official.get(number) or {}
        quote = quotes.get(number) or {}
        offer = (sheet.get("items") or {}).get(str(number)) or {}
        try:
            qty = Decimal(str(item.get("quantity") or "0"))
        except Exception:
            qty = Decimal("0")
        unit_cost = Decimal(str(quote.get("unit_cost") or "0")) if quote else Decimal("0")
        freight = Decimal(str(quote.get("freight") or "0")) if quote else Decimal("0")
        suggested = _suggested_sale(unit_cost, freight, qty, margin_pct) if quote and qty > 0 else None
        sale_raw = str(offer.get("sale_unit_price") or "").strip()
        sale = Decimal(sale_raw) if sale_raw else None
        organ = item.get("unit_estimate")
        try:
            organ_unit = Decimal(str(organ)) if organ not in (None, "") else None
        except Exception:
            organ_unit = None
        warn = ""
        if sale is not None and organ_unit is not None and sale > organ_unit:
            warn = "Acima do unitário do órgão"
        margin_txt = "—"
        if sale and sale > 0 and quote and qty > 0:
            landed = unit_cost + (freight / qty)
            margin_txt = f"{((sale - landed) / sale * Decimal('100')).quantize(Decimal('0.01'))}%"
        name = _clip_words(item.get("description") or "Item", 72)
        rows.append(
            "<tr>"
            f"<td>{number}</td><td>{_esc(name)}</td><td>{_esc(_qty_label(qty))}</td>"
            f"<td>{_esc(quote.get('supplier_name') or '—')}</td>"
            f"<td>{_brl(unit_cost) if quote else '—'}</td><td>{_brl(freight) if quote else '—'}</td>"
            f"<td>{_brl(suggested) if suggested is not None else '—'}</td>"
            f"<td>{_brl(sale) if sale is not None else '—'}</td>"
            f"<td>{margin_txt}</td><td>{_esc(warn)}</td></tr>"
        )
    if not rows:
        rows.append("<tr><td colspan='10'>Nenhum item nesta planilha.</td></tr>")
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Planilha de custos {_esc(key)}</title>
<style>
body {{ font-family: "IBM Plex Sans", sans-serif; color: #14202b; margin: 24px; }}
.banner {{ background: #fff4d6; border: 1px solid #ecd48a; padding: 10px 12px; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }}
th, td {{ border-bottom: 1px solid #d5dee6; text-align: left; padding: 8px 6px; vertical-align: top; }}
</style></head><body>
<p class="banner">Uso interno. Esta planilha não é impressa na proposta enviada ao órgão.</p>
<h1>Planilha de custos</h1>
<p>{_esc(key)} · margem desejada { _esc(profile.get("offer_margin_pct")) }%</p>
<p>{_esc(getattr(notice, "object_text", "") if notice else "")}</p>
<table>
<thead><tr><th>Item</th><th>Descrição</th><th>Qtd.</th><th>Fornecedor</th><th>Custo unitário</th><th>Frete</th><th>Preço sugerido</th><th>Nosso preço</th><th>Margem</th><th>Aviso</th></tr></thead>
<tbody>{''.join(rows)}</tbody>
</table>
</body></html>"""


_PLACEHOLDER_BRANDS = {
    "",
    "conforme o edital",
    "conforme o edital.",
    "a definir",
    "a definir na habilitação",
    "a definir na habilitacao",
}


def _real_brand(value: object) -> str:
    text = _plain(value)
    if text.casefold() in _PLACEHOLDER_BRANDS:
        return ""
    return text


def _clip_words(value: object, limit: int = 72) -> str:
    plain = _plain(value)
    if len(plain) <= limit:
        return plain
    cut = plain[: limit + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(".,;:-–— ")
    return (cut or plain[:limit].rstrip()) + "…"


def _first_sentence(value: object) -> str:
    plain = _plain(value)
    if not plain:
        return ""
    plain = re.split(r"\s+ESPECIFIC", plain, maxsplit=1, flags=re.IGNORECASE)[0]
    plain = re.split(r"\s+\d+\.\d*", plain, maxsplit=1)[0]
    sentence = re.split(r"(?<=[.!?])\s+(?!\d)", plain, maxsplit=1)[0].strip()
    if len(sentence) > 140:
        sentence = _clip_words(sentence, 140).rstrip("…")
    return sentence.strip(" .:-")


def _proposal_gaps(
    numbers: list[int],
    quotes: dict[int, dict],
    sheet: dict,
) -> list[str]:
    gaps: list[str] = []
    if not numbers:
        return ["Nenhum item do edital entrou nesta proposta."]
    for number in numbers:
        offer = (sheet.get("items") or {}).get(str(number)) or {}
        quote = quotes.get(number) or {}
        try:
            cost = Decimal(str(quote.get("unit_cost") or "0"))
        except Exception:
            cost = Decimal("0")
        if not quote or cost <= 0:
            gaps.append(f"Item {number}: falta a cotação de custo do fornecedor.")
        brand = _real_brand(offer.get("brand_model")) or _real_brand(quote.get("brand_model"))
        if not brand:
            gaps.append(f"Item {number}: falta marca e modelo.")
        if not str(offer.get("sale_unit_price") or "").strip():
            gaps.append(f"Item {number}: falta o preço de venda.")
    return gaps


def _plain(value: object) -> str:
    text = "" if value is None else str(value)
    text = (
        text.replace("&nbsp;", " ")
        .replace("&NBSP;", " ")
        .replace("&#160;", " ")
        .replace("&amp;", "&")
        .replace("&AMP;", "&")
    )
    text = re.sub(r"&#(\d+);", lambda match: chr(int(match.group(1))), text)
    return re.sub(r"\s+", " ", text).strip()


def _esc(value: object) -> str:
    text = "" if value is None else str(value)
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
