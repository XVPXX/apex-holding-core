"""Baixa a lista pública de CPU Mark e grava um cache local.

O arquivo fica em ``var/`` e não entra no git. Se o download falha, o cache
anterior permanece. A pontuação não é inventada.
"""

from __future__ import annotations

import json
import os
import re
from html import unescape
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_URL = "https://www.cpubenchmark.net/cpu_list.php"
_ROW = re.compile(
    r'<tr id="cpu\d+"><td><a [^>]*>([^<]+)</a></td><td>([\d,]+)</td>',
    re.IGNORECASE,
)


def cache_path() -> Path:
    raw = os.getenv("APEX_PASSMARK_CACHE") or "var/passmark_cpu_list.json"
    return Path(raw)


def parse_cpu_list_html(page: str) -> dict[str, int]:
    """Nome comercial → CPU Mark. A primeira coluna numérica da tabela é o índice."""
    found: dict[str, int] = {}
    for name, score in _ROW.findall(page or ""):
        clean = unescape(name).strip()
        digits = score.replace(",", "")
        if not clean or not digits.isdigit():
            continue
        found[clean] = int(digits)
    return found


def _fetch(url: str, timeout: float) -> str:
    request = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; ApexHolding/1.0)",
            "Accept": "text/html",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def sync_passmark_cache(
    *,
    url: str | None = None,
    path: Path | None = None,
    timeout: float = 30,
    fetcher: Callable[[str, float], str] | None = None,
    minimum_rows: int = 50,
) -> dict[str, object]:
    """Grava o cache. Falha de rede não apaga o arquivo existente."""
    target = path or cache_path()
    source = url or os.getenv("APEX_PASSMARK_URL") or DEFAULT_URL
    download = fetcher or _fetch
    try:
        page = download(source, timeout)
        table = parse_cpu_list_html(page)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        return _failed(target, f"Não foi possível baixar a lista PassMark ({exc}).")
    except Exception as exc:  # noqa: BLE001 — o comando não pode derrubar o cache
        return _failed(target, f"Não foi possível baixar a lista PassMark ({exc}).")
    if len(table) < minimum_rows:
        return _failed(
            target,
            f"A página trouxe {len(table)} processadores; o cache anterior foi mantido.",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
    temporary.replace(target)
    return {
        "ok": True,
        "count": len(table),
        "path": str(target),
        "message": f"{len(table)} processadores gravados em {target}.",
    }


def _failed(target: Path, message: str) -> dict[str, object]:
    kept = " O cache anterior foi mantido." if target.is_file() else " Nenhum cache foi gravado."
    return {
        "ok": False,
        "count": 0,
        "path": str(target),
        "message": message + kept,
    }


def main() -> int:
    result = sync_passmark_cache()
    print(result["message"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
