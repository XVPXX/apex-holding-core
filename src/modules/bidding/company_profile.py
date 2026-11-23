"""Perfil comercial da conta (um ativo agora; várias linhas depois).

Os CNAEs e a sede não estão cravados na busca: o catálogo de CNAE é
referência de domínio, e o perfil ativo (SQLite) diz quais códigos,
UFs, raio e alíquota valem. O seed só preenche a tabela vazia.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column

from src.modules.bidding.db_cache import BRASILIA, Base, get_engine
from src.modules.bidding.filters import fold_text

LOGGER = logging.getLogger("src.modules.bidding.company_profile")

# Catálogo de domínio (não é a empresa). Termos alimentam a busca.
CNAE_CATALOG: dict[str, dict[str, Any]] = {
    "4751-2/01": {
        "label": "Equipamentos e suprimentos de informática",
        "terms": ["notebook", "computador", "impressora", "monitor", "ssd"],
    },
    "4772-5/00": {
        "label": "Cosméticos, produtos de perfumaria e de higiene pessoal",
        "terms": ["cosmetico", "higiene pessoal", "shampoo", "sabonete"],
    },
    "4781-4/00": {
        "label": "Vestuário e acessórios",
        "terms": ["vestuario", "uniforme", "camiseta", "calcado"],
    },
    "4759-8/99": {
        "label": "Outros artigos de uso pessoal e doméstico",
        "terms": ["artigo domestico", "seguranca residencial", "utensilio"],
    },
    "4742-3/00": {
        "label": "Material elétrico",
        "terms": ["material eletrico", "lampada", "cabo eletrico", "disjuntor"],
    },
    "4789-0/05": {
        "label": "Produtos saneantes domissanitários",
        "terms": ["saneante", "material de limpeza", "detergente", "desinfetante"],
    },
    "4741-5/00": {
        "label": "Tintas e materiais para pintura",
        "terms": ["tinta", "verniz", "pintura"],
    },
    "4789-0/07": {
        "label": "Equipamentos para escritório",
        "terms": ["material de escritorio", "cadeira de escritorio", "fragmentadora"],
    },
    "4789-0/99": {
        "label": "Outros produtos não especificados (embalagens e afins)",
        "terms": ["embalagem", "sacola", "caixa de papelao"],
    },
    "4754-7/01": {
        "label": "Móveis",
        "terms": ["movel", "mesa", "armario", "estante"],
    },
    "4755-5/03": {
        "label": "Artigos de cama, mesa e banho",
        "terms": ["cama mesa e banho", "lencol", "toalha"],
    },
    "4744-0/03": {
        "label": "Materiais hidráulicos",
        "terms": ["material hidraulico", "registro", "tubo pvc"],
    },
    "4753-9/00": {
        "label": "Eletrodomésticos e equipamentos de áudio e vídeo",
        "terms": ["eletrodomestico", "ventilador", "televisor"],
    },
    "4744-0/01": {
        "label": "Ferragens e ferramentas",
        "terms": ["ferramenta", "parafuso", "fechadura"],
    },
    "4744-0/99": {
        "label": "Outros materiais de construção",
        "terms": ["material de construcao", "cimento", "argamassa"],
    },
    "4752-1/00": {
        "label": "Equipamentos de telefonia e comunicação",
        "terms": ["telefone", "radio comunicador", "headset"],
    },
}

# Aplicado uma vez, quando não existe perfil. Tudo é editável em Configurações.
# Repositório privado: a identidade fica neste seed e no SQLite local, não em fixture.
SEED_PROFILE: dict[str, Any] = {
    "display_name": "65.830.470 VINICIUS PAIVA DE ALMEIDA",
    "cnpj": "65.830.470/0001-28",
    "address": "Rua Aldo Furlani 21",
    "neighborhood": "Alto do Castelo",
    "cep": "36881-092",
    "email": "",
    "phone": "",
    "responsible": "Vinicius Paiva de Almeida",
    "offer_margin_pct": "20",
    "legal_form": "MEI",
    "city": "Muriaé",
    "uf": "MG",
    "lat": -21.1306,
    "lon": -42.3664,
    "radius_km": 150,
    "ufs": ["MG"],
    "tax_regime": "mei",
    "tax_percent": "6.00",
    "das_monthly": "76.90",
    "cnaes": list(CNAE_CATALOG.keys()),
    "primary_cnae": "4751-2/01",
    "alerts": {
        "enabled": True,
        "margin_threshold_pct": "20",
        "keywords": "",
        "ufs": ["MG"],
        "goods_only": True,
        "prefer_me_epp": True,
    },
}

_ME_EPP = (
    "exclusivo para me",
    "exclusiva para me",
    "me/epp",
    "me epp",
    "microempresa",
    "empresa de pequeno porte",
    "lc 123",
    "lei complementar 123",
    "art. 48",
    "artigo 48",
)
_GOODS_MODALITY = ("dispensa", "pregao", "pregão")
_SERVICE_HINTS = (
    "prestacao de servico",
    "servicos de",
    "locacao de mao",
    "contratacao de empresa",
)


class CompanyProfileRow(Base):
    """Uma linha por perfil. `is_active` escolhe o perfil corrente (sem multi-usuário ainda)."""

    __tablename__ = "company_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    is_active: Mapped[int] = mapped_column(Integer, default=1)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class SupplierRow(Base):
    """Cadastro de fornecedor do perfil ativo (não é multi-usuário ainda)."""

    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(256), default="")
    cnpj: Mapped[str] = mapped_column(String(32), default="")
    contact: Mapped[str] = mapped_column(String(256), default="")
    link: Mapped[str] = mapped_column(String(512), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class SupplierQuoteRow(Base):
    """Histórico de cotações. A margem usa a de menor custo por item."""

    __tablename__ = "supplier_quotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(Integer, default=1)
    supplier_id: Mapped[int] = mapped_column(Integer, default=0)
    control_number: Mapped[str] = mapped_column(String(128), default="")
    item_number: Mapped[int] = mapped_column(Integer, default=0)
    supplier_name: Mapped[str] = mapped_column(String(256), default="")
    unit_cost: Mapped[str] = mapped_column(String(32), default="")
    freight: Mapped[str] = mapped_column(String(32), default="0")
    brand_model: Mapped[str] = mapped_column(Text, default="")
    requirements_ack: Mapped[str] = mapped_column(Text, default="[]")
    checklist_json: Mapped[str] = mapped_column(Text, default="[]")
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


class OfferSheetRow(Base):
    """Preço de venda e condições da proposta. Não guarda custo de fornecedor."""

    __tablename__ = "offer_sheets"

    control_number: Mapped[str] = mapped_column(String(128), primary_key=True)
    profile_id: Mapped[int] = mapped_column(Integer, default=1)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(BRASILIA),
    )


def _money(value: object, default: str = "0") -> str:
    try:
        dec = Decimal(str(value).replace(",", "."))
    except Exception:
        dec = Decimal(default)
    return str(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _session(db_path: str | None = None) -> Session:
    engine = get_engine(db_path)
    Base.metadata.create_all(engine)
    _ensure_quote_supplier_column(engine)
    return Session(engine)


def _ensure_quote_supplier_column(engine) -> None:
    """Bancos antigos não tinham ``supplier_id`` na cotação."""
    from sqlalchemy import text

    try:
        with engine.begin() as conn:
            cols = {
                str(row[1])
                for row in conn.execute(text("PRAGMA table_info(supplier_quotes)"))
            }
            if cols and "supplier_id" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE supplier_quotes "
                        "ADD COLUMN supplier_id INTEGER NOT NULL DEFAULT 0"
                    )
                )
            if cols and "brand_model" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE supplier_quotes "
                        "ADD COLUMN brand_model TEXT NOT NULL DEFAULT ''"
                    )
                )
            if cols and "requirements_ack" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE supplier_quotes "
                        "ADD COLUMN requirements_ack TEXT NOT NULL DEFAULT '[]'"
                    )
                )
            if cols and "checklist_json" not in cols:
                conn.execute(
                    text(
                        "ALTER TABLE supplier_quotes "
                        "ADD COLUMN checklist_json TEXT NOT NULL DEFAULT '[]'"
                    )
                )
    except Exception:
        LOGGER.debug("company_profile.supplier_id_migrate_failed", exc_info=True)


def catalog_entry(code: str) -> dict[str, Any] | None:
    return CNAE_CATALOG.get((code or "").strip())


def normalize_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normaliza um payload de perfil sem assumir a empresa do seed."""
    src = dict(raw or {})
    alerts_in = src.get("alerts") if isinstance(src.get("alerts"), dict) else {}
    cnaes = []
    for code in src.get("cnaes") or []:
        text = str(code).strip()
        if text and text not in cnaes:
            cnaes.append(text)
    ufs = [str(u).strip().upper() for u in (src.get("ufs") or []) if str(u).strip()]
    alert_ufs = [
        str(u).strip().upper()
        for u in (alerts_in.get("ufs") or ufs)
        if str(u).strip()
    ]
    primary = str(src.get("primary_cnae") or (cnaes[0] if cnaes else "")).strip()
    return {
        "display_name": str(src.get("display_name") or "Perfil").strip() or "Perfil",
        "cnpj": str(src.get("cnpj") or "").strip(),
        "address": str(src.get("address") or "").strip(),
        "neighborhood": str(src.get("neighborhood") or "").strip(),
        "cep": str(src.get("cep") or "").strip(),
        "email": str(src.get("email") or "").strip(),
        "phone": str(src.get("phone") or "").strip(),
        "responsible": str(src.get("responsible") or "").strip(),
        "offer_margin_pct": _money(src.get("offer_margin_pct") or "20"),
        "legal_form": str(src.get("legal_form") or "").strip(),
        "city": str(src.get("city") or "").strip(),
        "uf": str(src.get("uf") or "").strip().upper(),
        "lat": src.get("lat"),
        "lon": src.get("lon"),
        "radius_km": int(src.get("radius_km") or 150),
        "ufs": ufs,
        "tax_regime": str(src.get("tax_regime") or "mei").strip().lower() or "mei",
        "tax_percent": _money(src.get("tax_percent") or "0"),
        "das_monthly": _money(
            src["das_monthly"]
            if src.get("das_monthly") not in (None, "")
            else ("76.90" if str(src.get("tax_regime") or "mei").strip().lower() in {"", "mei"} else "0")
        ),
        "cnaes": cnaes,
        "primary_cnae": primary,
        "alerts": {
            "enabled": bool(alerts_in.get("enabled", True)),
            "margin_threshold_pct": _money(alerts_in.get("margin_threshold_pct") or "20"),
            "keywords": str(alerts_in.get("keywords") or "").strip(),
            "ufs": alert_ufs,
            "goods_only": bool(alerts_in.get("goods_only", True)),
            "prefer_me_epp": bool(alerts_in.get("prefer_me_epp", True)),
        },
    }


def profile_public(row_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    body = normalize_profile(payload)
    body["id"] = row_id
    body["cnae_details"] = [
        {
            "code": code,
            "label": (catalog_entry(code) or {}).get("label") or code,
            "terms": list((catalog_entry(code) or {}).get("terms") or []),
            "primary": code == body["primary_cnae"],
            "known": code in CNAE_CATALOG,
        }
        for code in body["cnaes"]
    ]
    body["search_terms"] = search_terms_for(body)
    body["catalog"] = [
        {"code": code, "label": meta["label"], "terms": meta["terms"]}
        for code, meta in CNAE_CATALOG.items()
    ]
    return body


def search_terms_for(profile: dict[str, Any]) -> list[str]:
    """Termos de busca: keywords do alerta, senão termos dos CNAEs do perfil."""
    custom = str((profile.get("alerts") or {}).get("keywords") or "").strip()
    if custom:
        parts = [p.strip() for p in custom.replace(";", ",").split(",") if p.strip()]
        if parts:
            return parts
    seen: list[str] = []
    for code in profile.get("cnaes") or []:
        entry = catalog_entry(str(code))
        if not entry:
            continue
        for term in entry.get("terms") or []:
            if term not in seen:
                seen.append(str(term))
    return seen


_DEMO_SUPPLIERS = {"atacado zona da mata", "outro atacado"}
_PLACEHOLDER_NAMES = {"", "perfil", "perfil inicial"}


def _apply_identity_seed(payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Preenche a identidade só enquanto o perfil ainda é o placeholder vazio."""
    name = str(payload.get("display_name") or "").strip().casefold()
    if name not in _PLACEHOLDER_NAMES or str(payload.get("cnpj") or "").strip():
        return payload, False
    updated = dict(payload)
    for key in (
        "display_name",
        "cnpj",
        "address",
        "neighborhood",
        "cep",
        "email",
        "phone",
        "responsible",
        "offer_margin_pct",
    ):
        updated[key] = SEED_PROFILE[key]
    return updated, True


def _purge_demo_quotes(session: Session) -> None:
    """Remove cotações de demonstração. Não cria fornecedor de exemplo."""
    demo_ids = {
        int(row.id)
        for row in session.query(SupplierRow).all()
        if (row.name or "").strip().casefold() in _DEMO_SUPPLIERS
    }
    for row in list(session.query(SupplierRow).all()):
        if int(row.id) in demo_ids:
            session.delete(row)
    for row in list(session.query(SupplierQuoteRow).all()):
        name = (row.supplier_name or "").strip().casefold()
        if name in _DEMO_SUPPLIERS or int(row.supplier_id or 0) in demo_ids:
            session.delete(row)


def ensure_seed(db_path: str | None = None) -> dict[str, Any]:
    """Cria o perfil inicial só se a tabela estiver vazia."""
    with _session(db_path) as session:
        _purge_demo_quotes(session)
        row = session.query(CompanyProfileRow).filter_by(is_active=1).one_or_none()
        if row is None:
            row = (
                session.query(CompanyProfileRow)
                .order_by(CompanyProfileRow.id.asc())
                .first()
            )
        if row is None:
            row = CompanyProfileRow(
                is_active=1,
                payload_json=json.dumps(SEED_PROFILE, ensure_ascii=False),
                updated_at=datetime.now(BRASILIA),
            )
            session.add(row)
            session.commit()
            session.refresh(row)
        payload = json.loads(row.payload_json or "{}")
        payload, changed = _apply_identity_seed(payload)
        if changed:
            row.payload_json = json.dumps(normalize_profile(payload), ensure_ascii=False)
            row.updated_at = datetime.now(BRASILIA)
        session.commit()
        return profile_public(int(row.id), json.loads(row.payload_json or "{}"))


def get_offer_sheet(control_number: str, db_path: str | None = None) -> dict[str, Any]:
    profile = load_active_profile(db_path)
    key = (control_number or "").strip()
    with _session(db_path) as session:
        row = session.get(OfferSheetRow, key) if key else None
        payload = {}
        if row is not None and int(row.profile_id) == int(profile["id"]):
            try:
                payload = json.loads(row.payload_json or "{}")
            except (TypeError, ValueError):
                payload = {}
    items = payload.get("items") if isinstance(payload.get("items"), dict) else {}
    return {
        "control_number": key,
        "validity_days": int(payload.get("validity_days") or 60),
        "delivery": str(payload.get("delivery") or ""),
        "payment": str(payload.get("payment") or ""),
        "items": {
            str(number): {
                "sale_unit_price": _money(body.get("sale_unit_price") or "0")
                if str(body.get("sale_unit_price") or "").strip()
                else "",
                "brand_model": str(body.get("brand_model") or "").strip(),
            }
            for number, body in items.items()
            if isinstance(body, dict)
        },
        "offer_margin_pct": profile.get("offer_margin_pct") or "20.00",
    }


def save_offer_sheet(payload: dict[str, Any], db_path: str | None = None) -> dict[str, Any]:
    profile = load_active_profile(db_path)
    key = str(payload.get("control_number") or "").strip()
    if not key:
        raise ValueError("control_number é obrigatório.")
    raw_items = payload.get("items") if isinstance(payload.get("items"), dict) else {}
    cleaned = {
        str(number): {
            "sale_unit_price": _money(body.get("sale_unit_price") or "0")
            if str((body or {}).get("sale_unit_price") or "").strip()
            else "",
            "brand_model": str((body or {}).get("brand_model") or "").strip(),
        }
        for number, body in raw_items.items()
        if isinstance(body, dict)
    }
    try:
        validity = int(payload.get("validity_days") or 60)
    except (TypeError, ValueError):
        validity = 60
    validity = min(max(validity, 1), 365)
    stored = {
        "validity_days": validity,
        "delivery": str(payload.get("delivery") or "").strip(),
        "payment": str(payload.get("payment") or "").strip(),
        "items": cleaned,
    }
    with _session(db_path) as session:
        row = session.get(OfferSheetRow, key)
        if row is None:
            row = OfferSheetRow(control_number=key, profile_id=int(profile["id"]))
            session.add(row)
        row.profile_id = int(profile["id"])
        row.payload_json = json.dumps(stored, ensure_ascii=False)
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
    return get_offer_sheet(key, db_path)


def load_active_profile(db_path: str | None = None) -> dict[str, Any]:
    return ensure_seed(db_path)


def save_active_profile(payload: dict[str, Any], db_path: str | None = None) -> dict[str, Any]:
    """Atualiza o perfil ativo. Não cria usuário; a linha continua endereçável por id."""
    normalized = normalize_profile(payload)
    with _session(db_path) as session:
        row = session.query(CompanyProfileRow).filter_by(is_active=1).one_or_none()
        if row is None:
            row = CompanyProfileRow(is_active=1, payload_json="{}")
            session.add(row)
        row.payload_json = json.dumps(normalized, ensure_ascii=False)
        row.is_active = 1
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
        session.refresh(row)
        return profile_public(int(row.id), normalized)


def list_supplier_quotes(
    control_number: str,
    *,
    profile_id: int | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    profile = load_active_profile(db_path)
    pid = int(profile_id or profile["id"])
    key = (control_number or "").strip()
    with _session(db_path) as session:
        rows = (
            session.query(SupplierQuoteRow)
            .filter_by(profile_id=pid, control_number=key)
            .order_by(SupplierQuoteRow.item_number.asc(), SupplierQuoteRow.id.asc())
            .all()
        )
        return [_quote_dict(row) for row in rows]


def save_supplier_quote(payload: dict[str, Any], db_path: str | None = None) -> dict[str, Any]:
    profile = load_active_profile(db_path)
    pid = int(payload.get("profile_id") or profile["id"])
    control = str(payload.get("control_number") or "").strip()
    if not control:
        raise ValueError("control_number é obrigatório.")
    try:
        item_number = int(payload.get("item_number") or 0)
    except (TypeError, ValueError):
        item_number = 0
    supplier = str(payload.get("supplier_name") or "").strip() or "Fornecedor"
    unit = _money(payload.get("unit_cost"))
    if Decimal(unit) < 0:
        raise ValueError("unit_cost inválido.")
    freight = _money(payload.get("freight") or "0")
    note = str(payload.get("note") or "").strip()
    brand_model = str(payload.get("brand_model") or "").strip()
    supplier_id = int(payload.get("supplier_id") or 0)
    ack = payload.get("requirements_ack") if isinstance(payload.get("requirements_ack"), list) else []
    checklist = payload.get("checklist") if isinstance(payload.get("checklist"), list) else []
    ack_json = json.dumps([str(item) for item in ack], ensure_ascii=False)
    checklist_json = json.dumps(checklist, ensure_ascii=False)
    with _session(db_path) as session:
        row = SupplierQuoteRow(
            profile_id=pid,
            supplier_id=supplier_id,
            control_number=control,
            item_number=item_number,
            supplier_name=supplier,
            unit_cost=unit,
            freight=freight,
            brand_model=brand_model,
            requirements_ack=ack_json,
            checklist_json=checklist_json,
            note=note,
            updated_at=datetime.now(BRASILIA),
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        saved = _quote_dict(row)
    saved["tax_percent"] = profile.get("tax_percent")
    saved["tax_regime"] = profile.get("tax_regime")
    return saved


def _quote_dict(row: SupplierQuoteRow) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "profile_id": int(row.profile_id),
        "control_number": row.control_number,
        "item_number": int(row.item_number or 0),
        "supplier_id": int(getattr(row, "supplier_id", 0) or 0),
        "supplier_name": row.supplier_name,
        "unit_cost": row.unit_cost,
        "freight": row.freight or "0.00",
        "brand_model": getattr(row, "brand_model", "") or "",
        "requirements_ack": _json_list(getattr(row, "requirements_ack", "") or ""),
        "checklist": _json_list(getattr(row, "checklist_json", "") or ""),
        "note": row.note or "",
    }


def _json_list(raw: str) -> list:
    try:
        payload = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return payload if isinstance(payload, list) else []


def best_quotes_for_margin(
    control_number: str,
    *,
    db_path: str | None = None,
    descriptions: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Uma cotação por item: a de menor custo unitário + frete.

    Com o texto do item, cotação de equipamento sem marca ou sem
    confirmação de cada requisito fica de fora.
    """
    from src.modules.bidding.spec_match import parse_requirements, quote_counts_for_margin

    history = list_supplier_quotes(control_number, db_path=db_path)
    best: dict[int, tuple[Decimal, dict[str, Any]]] = {}
    for row in history:
        number = int(row.get("item_number") or 0)
        if descriptions is not None:
            requirements = parse_requirements(descriptions.get(number) or "")
            if not quote_counts_for_margin(row, requirements):
                continue
        try:
            score = Decimal(str(row["unit_cost"])) + Decimal(str(row.get("freight") or "0"))
        except Exception:
            continue
        number = int(row.get("item_number") or 0)
        current = best.get(number)
        if current is None or score < current[0]:
            marked = dict(row)
            marked["is_best"] = True
            best[number] = (score, marked)
    return [pair[1] for pair in best.values()]


def list_suppliers(db_path: str | None = None) -> list[dict[str, Any]]:
    profile = load_active_profile(db_path)
    with _session(db_path) as session:
        rows = (
            session.query(SupplierRow)
            .filter_by(profile_id=int(profile["id"]))
            .order_by(SupplierRow.name.asc())
            .all()
        )
        return [_supplier_dict(row) for row in rows]


def save_supplier(payload: dict[str, Any], db_path: str | None = None) -> dict[str, Any]:
    profile = load_active_profile(db_path)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("name é obrigatório.")
    with _session(db_path) as session:
        row_id = int(payload.get("id") or 0)
        row = session.get(SupplierRow, row_id) if row_id else None
        if row is None or int(row.profile_id) != int(profile["id"]):
            row = SupplierRow(profile_id=int(profile["id"]))
            session.add(row)
        row.name = name
        row.cnpj = str(payload.get("cnpj") or "").strip()
        row.contact = str(payload.get("contact") or "").strip()
        row.link = str(payload.get("link") or "").strip()
        row.notes = str(payload.get("notes") or "").strip()
        row.updated_at = datetime.now(BRASILIA)
        session.commit()
        session.refresh(row)
        return _supplier_dict(row)


def _supplier_dict(row: SupplierRow) -> dict[str, Any]:
    return {
        "id": int(row.id),
        "profile_id": int(row.profile_id),
        "name": row.name,
        "cnpj": row.cnpj or "",
        "contact": row.contact or "",
        "link": row.link or "",
        "notes": row.notes or "",
    }


def _blob(notice: Any) -> str:
    parts = [
        getattr(notice, "object_text", "") or "",
        getattr(notice, "complementary_info", "") or "",
        getattr(notice, "modality_name", "") or "",
        getattr(notice, "agency_name", "") or "",
    ]
    return fold_text(" ".join(parts))


def relevance_for_notice(notice: Any, profile: dict[str, Any] | None = None) -> dict[str, Any]:
    """Pontua o edital contra o perfil (0–100). Não filtra sozinho."""
    prof = normalize_profile(profile or SEED_PROFILE)
    text = _blob(notice)
    score = 0
    reasons: list[str] = []
    matched_terms: list[str] = []
    for code in prof["cnaes"]:
        entry = catalog_entry(code)
        if not entry:
            continue
        for term in entry.get("terms") or []:
            folded = fold_text(str(term))
            if folded and folded in text:
                matched_terms.append(str(term))
    if matched_terms:
        gain = min(40, 12 + 7 * (len(set(matched_terms)) - 1))
        score += gain
        reasons.append("CNAE: " + ", ".join(dict.fromkeys(matched_terms)))
    modality = fold_text(getattr(notice, "modality_name", "") or "")
    if any(hint in modality or hint in text for hint in ("dispensa", "pregao")):
        score += 15
        reasons.append("Dispensa ou pregão")
    goods = not any(hint in text for hint in _SERVICE_HINTS)
    if goods:
        score += 10
        reasons.append("Indício de bens")
    else:
        reasons.append("Indício de serviço")
    if any(hint in text for hint in _ME_EPP):
        score += 15
        reasons.append("ME/EPP (LC 123)")
    uf = (getattr(notice, "uf", "") or "").strip().upper()
    preferred = set(prof["ufs"] or [])
    if uf and uf in preferred:
        score += 12
        reasons.append(f"UF {uf}")
    if uf and uf == (prof.get("uf") or ""):
        score += 8
        reasons.append("UF da sede")
    city = fold_text(getattr(notice, "municipality", "") or "")
    home = fold_text(prof.get("city") or "")
    if city and home and (city == home or home in city):
        score += 10
        reasons.append("Município da sede")
    score = max(0, min(100, score))
    if score >= 70:
        band = "alta"
    elif score >= 40:
        band = "media"
    elif score > 0:
        band = "baixa"
    else:
        band = "nenhuma"
    return {
        "score": score,
        "band": band,
        "reasons": reasons,
        "matched_terms": list(dict.fromkeys(matched_terms)),
    }
