"""Confere uma oferta contra a especificação do item, requisito por requisito.

A extração é determinística. Um cliente Grok só entra quando ``XAI_API_KEY``
está definida. Pontuação PassMark de um modelo citado na oferta só entra se
houver uma tabela (arquivo local ou a tabela injetada no teste). Oferta com
qualquer falha ou qualquer requisito sem confirmação não entra na margem.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Mapping

from src.modules.bidding.filters import fold_text

LOGGER = logging.getLogger("src.modules.bidding.spec_match")

_PLACEHOLDER_BRANDS = {
    "",
    "conforme o edital",
    "conforme o edital.",
    "a definir",
    "a definir na habilitação",
    "a definir na habilitacao",
}
_CPU_MODEL = re.compile(
    r"\b((?:intel\s+)?core\s+i[3579][\s-]?\d{4,5}[a-z0-9]*)\b"
    r"|\b((?:amd\s+)?ryzen\s+[3579][\s-]?\d{4}[a-z0-9]*)\b",
    re.IGNORECASE,
)
_PONTOS = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d{4,6})\s*pontos", re.IGNORECASE)


@dataclass(frozen=True)
class Requirement:
    id: str
    label: str
    kind: str
    minimum: str = ""
    expected: str = ""


@dataclass(frozen=True)
class Check:
    id: str
    label: str
    status: str
    detail: str = ""


def parse_requirements(
    text: str,
    *,
    grok_client: Any | None = None,
) -> list[Requirement]:
    """Monta o checklist a partir do texto do item. Regex primeiro."""
    found = _regex_requirements(text)
    if grok_client is None or not (os.getenv("XAI_API_KEY") or "").strip():
        return found
    extra = _grok_requirements(text, grok_client)
    known = {item.id for item in found}
    for item in extra:
        if item.id not in known:
            found.append(item)
            known.add(item.id)
    return found


def is_equipment_spec(requirements: list[Requirement]) -> bool:
    """Especificação de computador, não um componente solto (SSD, mouse)."""
    ids = {item.id for item in requirements}
    return bool(ids & {"cpu_passmark", "gpu", "cpu_cores", "office"})


def query_from_requirements(requirements: list[Requirement]) -> str:
    """Busca montada só com o que decide o produto. Não usa slot SATA nem 2,5\"."""
    by_id = {item.id: item for item in requirements}
    parts: list[str] = []
    product = by_id.get("produto")
    if product is not None:
        parts.append(product.expected or "computador")
    if "form" in by_id:
        parts.append("SFF")
    if "cpu_cores" in by_id:
        parts.append(f"{by_id['cpu_cores'].minimum} nucleos")
    if "cpu_threads" in by_id:
        parts.append(f"{by_id['cpu_threads'].minimum} threads")
    if "ram" in by_id:
        parts.append(f"{by_id['ram'].minimum}GB")
    if "ram_type" in by_id:
        parts.append(by_id["ram_type"].expected.upper())
    if "storage" in by_id:
        parts.append(f"SSD {by_id['storage'].minimum}GB")
    if "storage_type" in by_id:
        parts.append("NVMe")
    if "gpu" in by_id:
        parts.append(by_id["gpu"].expected.upper())
    if "os" in by_id:
        parts.append("Windows 11 Pro")
    if "office" in by_id:
        parts.append("Office Home and Business")
    return " ".join(parts)


def requirements_as_dicts(requirements: list[Requirement]) -> list[dict[str, str]]:
    return [asdict(item) for item in requirements]


def evaluate_offer(
    offer_text: str,
    requirements: list[Requirement],
    *,
    passmark_table: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """pass / fail / unknown por requisito. unknown nunca conta como compatível."""
    offer = _plain(offer_text)
    folded = fold_text(offer)
    table = passmark_table if passmark_table is not None else load_passmark_cache()
    loose = _looks_like_loose_part(folded)
    checks: list[Check] = []
    for requirement in requirements:
        checks.append(_check_one(requirement, offer, folded, loose, table))
    failed = [item.label for item in checks if item.status == "fail"]
    unknown = [item.label for item in checks if item.status == "unknown"]
    if not requirements:
        status = "compativel"
    elif failed:
        status = "incompativel"
    elif unknown:
        status = "verificar"
    else:
        status = "compativel"
    return {
        "status": status,
        "checks": [asdict(item) for item in checks],
        "failed": failed,
        "unknown": unknown,
        "counts_for_margin": status == "compativel" and bool(requirements or offer),
    }


def gap_note(
    requirements: list[Requirement],
    verdicts: list[dict[str, Any]] | None = None,
) -> str:
    """Texto quando nenhuma oferta passou em todos os requisitos."""
    verdicts = verdicts or []
    if any(item.get("counts_for_margin") for item in verdicts):
        return ""
    failed: list[str] = []
    for item in verdicts:
        for label in item.get("failed") or []:
            if label not in failed:
                failed.append(str(label))
    if failed:
        return "Nenhum produto compatível encontrado. Falhou: " + "; ".join(failed[:8]) + "."
    pending = [item.label for item in requirements if item.id != "produto"][:8]
    if pending:
        return (
            "Nenhum produto compatível encontrado. "
            "Ainda há requisitos sem confirmação: " + "; ".join(pending) + "."
        )
    return "Nenhum produto compatível encontrado."


def choose_compatible_price(
    candidates: list[dict[str, Any]],
    requirements: list[Requirement],
    *,
    passmark_table: Mapping[str, int] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Menor preço entre ofertas que passam em tudo. verificar não entra."""
    verdicts: list[dict[str, Any]] = []
    winners: list[tuple[float, dict[str, Any]]] = []
    for candidate in candidates:
        body = " ".join(
            str(candidate.get(key) or "")
            for key in ("title", "specs", "snippet")
        )
        verdict = evaluate_offer(body, requirements, passmark_table=passmark_table)
        verdicts.append(verdict)
        if not verdict["counts_for_margin"]:
            continue
        price = candidate.get("price")
        try:
            amount = float(price)
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue
        winners.append((amount, candidate))
    if winners:
        winners.sort(key=lambda item: item[0])
        return winners[0][1], ""
    return None, gap_note(requirements, verdicts)


def quote_counts_for_margin(
    quote: Mapping[str, Any] | None,
    requirements: list[Requirement],
) -> bool:
    """Cotação manual só conta com marca/modelo e confirmação de cada requisito."""
    if not is_equipment_spec(requirements):
        return True
    if not quote:
        return False
    if not _real_brand(quote.get("brand_model")):
        return False
    acked = set(_ack_ids(quote.get("requirements_ack")))
    return {item.id for item in requirements} <= acked


def load_passmark_cache(path: str | None = None) -> dict[str, int]:
    """Lê o cache local. Não baixa a lista e não inventa pontuação."""
    raw_path = path or os.getenv("APEX_PASSMARK_CACHE") or "var/passmark_cpu_list.json"
    try:
        with open(raw_path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    table: dict[str, int] = {}
    for name, score in payload.items():
        try:
            table[str(name)] = int(score)
        except (TypeError, ValueError):
            continue
    return table


def lookup_passmark(model: str, table: Mapping[str, int] | None) -> int | None:
    if not model or not table:
        return None
    wanted = _cpu_key(model)
    if not wanted:
        return None
    for name, score in table.items():
        key = _cpu_key(str(name))
        if key and (key == wanted or wanted in key or key in wanted):
            try:
                return int(score)
            except (TypeError, ValueError):
                return None
    return None


def _regex_requirements(text: str) -> list[Requirement]:
    raw = _plain(text)
    folded = fold_text(raw)
    if not folded:
        return []
    found: list[Requirement] = []
    product = _product_kind(folded)
    if product:
        found.append(
            Requirement(
                "produto",
                "Microcomputador" if product == "microcomputador" else "Notebook",
                "presence",
                expected=product,
            )
        )
    passmark = _cpu_passmark(folded)
    if passmark:
        found.append(
            Requirement(
                "cpu_passmark",
                f"CPU PassMark de no mínimo {passmark} pontos",
                "minimum",
                minimum=str(passmark),
            )
        )
    cores = _first_int(r"(\d+)\s*(?:\([^)]{0,24}\))?\s*nucleos", folded)
    if cores:
        found.append(Requirement("cpu_cores", f"Pelo menos {cores} núcleos", "minimum", minimum=str(cores)))
    threads = _first_int(r"(\d+)\s*threads", folded)
    if threads:
        found.append(Requirement("cpu_threads", f"Pelo menos {threads} threads", "minimum", minimum=str(threads)))
    clock = _first_float(r"(\d+[.,]\d+)\s*ghz", folded)
    if clock:
        found.append(Requirement("cpu_clock", f"Clock de no mínimo {clock} GHz", "minimum", minimum=clock))
    cache = _cache_mb(folded)
    if cache:
        found.append(Requirement("cpu_cache", f"Cache de no mínimo {cache} MB", "minimum", minimum=str(cache)))
    if re.search(r"ultima geracao|geracao atual|geracao mais recente|7\s*nm", folded):
        found.append(
            Requirement(
                "cpu_generation",
                "Processador de geração atual",
                "presence",
                expected="geracao",
            )
        )
    ram = _ram_gb(folded)
    if ram:
        found.append(Requirement("ram", f"Memória RAM de no mínimo {ram} GB", "minimum", minimum=str(ram)))
    if "ddr5" in folded:
        found.append(Requirement("ram_type", "Memória DDR5", "presence", expected="ddr5"))
    storage = _storage_gb(folded)
    if storage:
        found.append(Requirement("storage", f"SSD de no mínimo {storage} GB", "minimum", minimum=str(storage)))
    if storage and "nvme" in folded:
        found.append(Requirement("storage_type", "SSD NVMe", "presence", expected="nvme"))
    if re.search(r"rtx\s*4050", folded):
        found.append(Requirement("gpu", "GPU RTX 4050 ou superior", "presence", expected="rtx 4050"))
    vram = _vram_gb(folded)
    if vram:
        found.append(Requirement("vram", f"VRAM de no mínimo {vram} GB", "minimum", minimum=str(vram)))
    g3d = _gpu_passmark(folded)
    if g3d:
        found.append(
            Requirement(
                "gpu_passmark",
                f"GPU PassMark G3D de no mínimo {g3d} pontos",
                "minimum",
                minimum=str(g3d),
            )
        )
    if "windows 11 pro" in folded:
        found.append(Requirement("os", "Windows 11 Pro", "presence", expected="windows 11 pro"))
    if "office home and business" in folded or "office home & business" in folded:
        found.append(
            Requirement(
                "office",
                "Office Home and Business",
                "presence",
                expected="office",
            )
        )
    if re.search(r"\bsff\b|small form|smail form", folded):
        found.append(Requirement("form", "Gabinete small form factor (SFF)", "presence", expected="sff"))
    usb = _first_int(r"(\d+)\s*(?:\([^)]{0,24}\))?\s*portas usb", folded)
    if usb:
        found.append(Requirement("usb", f"Pelo menos {usb} portas USB", "minimum", minimum=str(usb)))
    if re.search(r"tpm\s*2", folded):
        found.append(Requirement("tpm", "TPM 2.0", "presence", expected="tpm"))
    screen = _first_float(r"tamanho entre\s*(\d+[.,]\d+)", folded)
    if screen:
        found.append(Requirement("screen", f"Tela a partir de {screen} polegadas", "minimum", minimum=screen))
    warranty = re.search(r"garantia[^.]{0,40}?(\d+)\s*meses", folded)
    if warranty:
        found.append(
            Requirement(
                "warranty",
                f"Garantia de {warranty.group(1)} meses",
                "presence",
                expected="garantia",
                minimum=warranty.group(1),
            )
        )
    return found


def _check_one(
    requirement: Requirement,
    offer: str,
    folded: str,
    loose: bool,
    table: Mapping[str, int],
) -> Check:
    if requirement.id == "produto" and loose:
        return Check(requirement.id, requirement.label, "fail", "A oferta descreve uma peça, não o equipamento.")
    if requirement.id == "cpu_passmark":
        return _check_passmark(requirement, folded, table)
    if requirement.kind == "minimum" and requirement.minimum:
        return _check_minimum(requirement, folded)
    return _check_presence(requirement, folded)


def _check_passmark(
    requirement: Requirement,
    folded: str,
    table: Mapping[str, int],
) -> Check:
    stated = _cpu_passmark(folded)
    if stated is None:
        model = _cpu_model(folded)
        stated = lookup_passmark(model, table) if model else None
        if stated is None:
            detail = "Sem pontuação e sem modelo na lista PassMark." if model else "A oferta não informa o PassMark."
            return Check(requirement.id, requirement.label, "unknown", detail)
    needed = int(requirement.minimum or "0")
    if stated >= needed:
        return Check(requirement.id, requirement.label, "pass", f"{stated} pontos")
    return Check(requirement.id, requirement.label, "fail", f"{stated} pontos, abaixo de {needed}")


def _check_minimum(requirement: Requirement, folded: str) -> Check:
    needed_raw = requirement.minimum.replace(",", ".")
    if requirement.id == "cpu_clock" or requirement.id == "screen":
        found = _numbers(requirement.id, folded, decimal=True)
        if not found:
            return Check(requirement.id, requirement.label, "unknown", "Valor não informado na oferta.")
        best = max(found)
        if best + 1e-9 >= float(needed_raw):
            return Check(requirement.id, requirement.label, "pass", str(best))
        return Check(requirement.id, requirement.label, "fail", str(best))
    found_int = _numbers(requirement.id, folded, decimal=False)
    if not found_int:
        return Check(requirement.id, requirement.label, "unknown", "Valor não informado na oferta.")
    best_int = int(max(found_int))
    if best_int >= int(float(needed_raw)):
        return Check(requirement.id, requirement.label, "pass", str(best_int))
    return Check(requirement.id, requirement.label, "fail", str(best_int))


def _check_presence(requirement: Requirement, folded: str) -> Check:
    expected = fold_text(requirement.expected)
    if requirement.id == "gpu":
        return _check_gpu(requirement, folded)
    if requirement.id == "storage_type":
        if "nvme" in folded:
            return Check(requirement.id, requirement.label, "pass", "NVMe")
        if "sata" in folded:
            return Check(requirement.id, requirement.label, "fail", "A oferta cita SATA, não NVMe.")
        return Check(requirement.id, requirement.label, "unknown", "Interface não informada.")
    if requirement.id == "os":
        if "windows 11" in folded:
            return Check(requirement.id, requirement.label, "pass", "")
        if "windows 10" in folded or "windows 7" in folded:
            return Check(requirement.id, requirement.label, "fail", "Sistema diferente de Windows 11.")
        return Check(requirement.id, requirement.label, "unknown", "Sistema não informado.")
    if requirement.id == "cpu_generation":
        if re.search(r"geracao|7\s*nm|1[3-5]a|\bryzen\s*[67]", folded):
            return Check(requirement.id, requirement.label, "pass", "")
        return Check(requirement.id, requirement.label, "unknown", "Geração não informada.")
    if requirement.id == "form":
        if re.search(r"\bsff\b|small form|smail form|mini pc", folded):
            return Check(requirement.id, requirement.label, "pass", "")
        return Check(requirement.id, requirement.label, "unknown", "Formato não informado.")
    if requirement.id == "produto":
        if expected and expected in folded:
            return Check(requirement.id, requirement.label, "pass", "")
        if expected == "microcomputador" and "desktop" in folded:
            return Check(requirement.id, requirement.label, "pass", "")
        return Check(requirement.id, requirement.label, "unknown", "Tipo de equipamento não informado.")
    if expected and expected in folded:
        return Check(requirement.id, requirement.label, "pass", "")
    return Check(requirement.id, requirement.label, "unknown", "Não aparece na oferta.")


def _check_gpu(requirement: Requirement, folded: str) -> Check:
    match = re.search(r"rtx\s*(\d{4})", folded)
    if not match:
        return Check(requirement.id, requirement.label, "unknown", "Modelo da GPU não informado.")
    found = int(match.group(1))
    needed = 4050
    needed_match = re.search(r"(\d{4})", requirement.expected or "")
    if needed_match:
        needed = int(needed_match.group(1))
    if found >= needed:
        return Check(requirement.id, requirement.label, "pass", f"RTX {found}")
    return Check(requirement.id, requirement.label, "fail", f"RTX {found}")


def _numbers(requirement_id: str, folded: str, *, decimal: bool) -> list[float]:
    if requirement_id == "cpu_cores":
        return [float(n) for n in re.findall(r"(\d+)\s*(?:\([^)]{0,24}\))?\s*nucleos", folded)]
    if requirement_id == "cpu_threads":
        return [float(n) for n in re.findall(r"(\d+)\s*threads", folded)]
    if requirement_id == "cpu_clock":
        return [_float_token(token) for token in re.findall(r"(\d+[.,]\d+)\s*ghz", folded)]
    if requirement_id == "cpu_cache":
        return [float(n) for n in re.findall(r"(\d+)\s*mb", folded)]
    if requirement_id == "ram":
        window = re.search(r"memoria ram(.{0,80})", folded)
        source = window.group(1) if window else folded
        return [float(n) for n in re.findall(r"(\d{1,3})\s*gb", source)]
    if requirement_id == "storage":
        return [float(n) for n in re.findall(r"(\d{2,4})\s*gb", folded) if int(n) >= 128]
    if requirement_id == "vram":
        window = re.search(r"(?:vram|memoria de video).{0,40}?(\d+)\s*gb", folded)
        return [float(window.group(1))] if window else []
    if requirement_id == "usb":
        return [float(n) for n in re.findall(r"(\d+)\s*(?:\([^)]{0,24}\))?\s*portas usb", folded)]
    if requirement_id == "gpu_passmark":
        score = _gpu_passmark(folded)
        return [float(score)] if score else []
    if requirement_id == "screen":
        return [_float_token(token) for token in re.findall(r"(\d+[.,]\d+)", folded)]
    if decimal:
        return [_float_token(token) for token in re.findall(r"(\d+[.,]\d+)", folded)]
    return [float(n) for n in re.findall(r"(\d+)", folded)]


def _grok_requirements(text: str, client: Any) -> list[Requirement]:
    prompt = (
        "Extraia requisitos que o texto exige e que caibam nestes ids: "
        "warranty, screen, monitor, usb, tpm. "
        "Responda só um JSON array de objetos {id, label, kind, minimum, expected}. "
        "Se não houver, responda [].\n\n"
        + _plain(text)[:4000]
    )
    try:
        completion = client.complete(prompt, system="Você extrai requisitos de edital. Só JSON.", max_completion_tokens=400)
        raw = getattr(completion, "text", "") or ""
    except Exception as exc:  # noqa: BLE001 — Grok é opcional
        LOGGER.info("spec_match.grok_skipped error=%s", exc)
        return []
    return _requirements_from_json(raw)


def _requirements_from_json(raw: str) -> list[Requirement]:
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if not match:
        return []
    try:
        payload = json.loads(match.group(0))
    except ValueError:
        return []
    found: list[Requirement] = []
    allowed = {"warranty", "screen", "monitor", "usb", "tpm"}
    if not isinstance(payload, list):
        return []
    for row in payload:
        if not isinstance(row, dict):
            continue
        req_id = str(row.get("id") or "").strip()
        if req_id not in allowed:
            continue
        found.append(
            Requirement(
                req_id,
                str(row.get("label") or req_id),
                str(row.get("kind") or "presence"),
                minimum=str(row.get("minimum") or ""),
                expected=str(row.get("expected") or ""),
            )
        )
    return found


def _plain(value: str) -> str:
    text = value or ""
    text = re.sub(r"&nbsp;", " ", text, flags=re.IGNORECASE)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _product_kind(folded: str) -> str:
    if "microcomputador" in folded or re.search(r"\bsff\b|small form|smail form", folded):
        return "microcomputador"
    if "notebook" in folded:
        return "notebook"
    if "desktop" in folded:
        return "microcomputador"
    return ""


def _looks_like_loose_part(folded: str) -> bool:
    computer = any(token in folded for token in ("microcomputador", "notebook", "desktop", "computador", "windows"))
    part = any(token in folded for token in ("sata", "ssd", "nvme", "2.5", "2,5"))
    return part and not computer


def _cpu_passmark(folded: str) -> int | None:
    for match in _PONTOS.finditer(folded):
        window = folded[max(0, match.start() - 48) : match.end() + 48]
        if "g3d" in window:
            continue
        return int(match.group(1).replace(".", ""))
    return None


def _gpu_passmark(folded: str) -> int | None:
    match = re.search(r"(\d{1,3}(?:\.\d{3})+|\d{4,6})\s*pontos.{0,48}g3d", folded)
    if not match:
        match = re.search(r"g3d.{0,48}(\d{1,3}(?:\.\d{3})+|\d{4,6})\s*pontos", folded)
    if not match:
        return None
    return int(match.group(1).replace(".", ""))


def _ram_gb(folded: str) -> int | None:
    match = re.search(r"memoria ram.{0,80}?(\d{1,3})\s*gb", folded)
    if match:
        return int(match.group(1))
    return None


def _vram_gb(folded: str) -> int | None:
    match = re.search(r"(?:vram|memoria de video)[^0-9]{0,40}(\d{1,2})\s*gb", folded)
    if match:
        return int(match.group(1))
    return None


def _storage_gb(folded: str) -> int | None:
    match = re.search(r"(?:ssd|armazenamento)[^0-9]{0,50}(\d{2,4})\s*gb", folded)
    if match:
        return int(match.group(1))
    return None


def _cache_mb(folded: str) -> int | None:
    match = re.search(r"(\d+)\s*mb de cache", folded)
    if match:
        return int(match.group(1))
    match = re.search(r"cache[^0-9]{0,40}(\d+)\s*mb", folded)
    if match:
        return int(match.group(1))
    return None


def _cpu_model(folded: str) -> str:
    match = _CPU_MODEL.search(folded)
    if not match:
        return ""
    return next(group for group in match.groups() if group)


def _cpu_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold_text(value))


def _first_int(pattern: str, folded: str) -> int | None:
    match = re.search(pattern, folded)
    if not match:
        return None
    return int(match.group(1))


def _first_float(pattern: str, folded: str) -> str:
    match = re.search(pattern, folded)
    if not match:
        return ""
    return match.group(1).replace(",", ".")


def _float_token(token: str) -> float:
    return float(token.replace(",", "."))


def _real_brand(value: object) -> str:
    text = _plain("" if value is None else str(value))
    if text.casefold() in _PLACEHOLDER_BRANDS:
        return ""
    return text


def _ack_ids(value: object) -> list[str]:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except ValueError:
            return [part.strip() for part in raw.split(",") if part.strip()]
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
