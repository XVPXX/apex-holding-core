"""Worker CLI/cron: varre o PNCP e persiste avisos no SQLite local (sem fallback sim)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Sequence

from src.modules.bidding.auto_scanner import DEFAULT_KEYWORDS, resolve_keywords
from src.modules.bidding.db_cache import BiddingDbCache, DB_PATH_ENV
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BRAZIL_UFS,
    DEEP_QUERY_MAX_PAGES,
    PROPOSTA_MAX_PAGES,
    BiddingNotice,
    PncpClient,
    PncpError,
)

LOGGER = logging.getLogger("src.modules.bidding.pncp_sync_worker")


@dataclass
class SyncReport:
    """Resultado agregado de uma sincronização."""

    keywords: tuple[str, ...] = ()
    ufs: tuple[str, ...] = ()
    fetched: int = 0
    upserted: int = 0
    errors: list[str] = field(default_factory=list)
    db_path: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors


def resolve_ufs(raw: Sequence[str] | None = None) -> tuple[str, ...]:
    """UFs a varrer; `()` explícito = nenhuma; `None` consulta `APEX_SYNC_UFS`."""
    if raw is None:
        env = (os.getenv("APEX_SYNC_UFS") or "").strip()
        if env:
            raw = [p.strip() for p in env.replace(";", ",").split(",")]
        else:
            return ()
    cleaned: list[str] = []
    for part in raw:
        uf = (part or "").strip().upper()
        if not uf or uf in ("ALL", "*"):
            continue
        if uf not in BRAZIL_UFS:
            LOGGER.warning("pncp_sync.skip_invalid_uf uf=%s", uf)
            continue
        if uf not in cleaned:
            cleaned.append(uf)
    return tuple(cleaned)


def sync_pncp_to_cache(
    *,
    keywords: Sequence[str] | None = None,
    ufs: Sequence[str] | None = None,
    pncp_client: PncpClient | None = None,
    db_cache: BiddingDbCache | None = None,
    max_pages: int = 3,
    uf_max_pages: int | None = None,
) -> SyncReport:
    """Busca PNCP ao vivo (timeout 30s do cliente) e faz upsert no SQLite.

    Produção: **sem** fallback silencioso para `sim`. Falhas PNCP entram em `errors`.
    """
    # keywords=() explícito = sem termos; None = defaults/env.
    if keywords is not None and len(tuple(keywords)) == 0:
        terms: tuple[str, ...] = ()
    else:
        terms = resolve_keywords(keywords)
    uf_list = resolve_ufs(ufs)
    client = pncp_client or PncpClient(use_cache=True)
    cache = db_cache or BiddingDbCache()
    report = SyncReport(keywords=terms, ufs=uf_list, db_path=str(cache.db_path))
    seen: set[str] = set()
    batch: list[BiddingNotice] = []
    pages = max(1, int(max_pages))
    uf_pages = max(1, int(uf_max_pages if uf_max_pages is not None else min(pages, PROPOSTA_MAX_PAGES)))

    for keyword in terms:
        try:
            scan = client.buscar_periodo(
                keyword,
                data_inicio=None,
                data_fim=None,
                max_pages=min(pages, DEEP_QUERY_MAX_PAGES),
                somente_ativas=True,
            )
            report.fetched += len(scan.items)
            for notice in scan.items:
                key = (notice.control_number or "").strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                batch.append(notice)
            LOGGER.info(
                "pncp_sync.keyword term=%s items=%s source=%s",
                keyword,
                len(scan.items),
                scan.source,
            )
        except PncpError as exc:
            msg = f"keyword={keyword}: {exc}"
            LOGGER.warning("pncp_sync.keyword_failed %s", msg)
            report.errors.append(msg)
        except Exception as exc:  # pragma: no cover - guardrail
            msg = f"keyword={keyword}: {exc}"
            LOGGER.exception("pncp_sync.keyword_unexpected")
            report.errors.append(msg)

    for uf in uf_list:
        try:
            # Horizonte sintético (+60d) só no HTTP — evita import circular com dashboard.
            from datetime import datetime, timedelta

            data_final = (
                datetime.now(BRASILIA).date() + timedelta(days=60)
            ).strftime("%Y%m%d")
            scan = client.consultar_periodo(
                data_final,
                q="",
                uf=uf,
                max_pages=uf_pages,
            )
            report.fetched += len(scan.items)
            for notice in scan.items:
                key = (notice.control_number or "").strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                batch.append(notice)
            LOGGER.info(
                "pncp_sync.uf uf=%s items=%s source=%s",
                uf,
                len(scan.items),
                scan.source,
            )
        except PncpError as exc:
            msg = f"uf={uf}: {exc}"
            LOGGER.warning("pncp_sync.uf_failed %s", msg)
            report.errors.append(msg)
        except Exception as exc:  # pragma: no cover
            msg = f"uf={uf}: {exc}"
            LOGGER.exception("pncp_sync.uf_unexpected")
            report.errors.append(msg)

    try:
        report.upserted = cache.upsert_notices(batch)
    except Exception as exc:
        msg = f"upsert: {exc}"
        LOGGER.exception("pncp_sync.upsert_failed")
        report.errors.append(msg)

    LOGGER.info(
        "pncp_sync.done fetched=%s unique=%s upserted=%s errors=%s db=%s",
        report.fetched,
        len(seen),
        report.upserted,
        len(report.errors),
        report.db_path,
    )
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.modules.bidding.pncp_sync_worker",
        description=(
            "Sincroniza avisos PNCP (live, timeout 30s) para o SQLite local "
            f"({DB_PATH_ENV}). Alimenta o dashboard para respostas <50ms."
        ),
    )
    parser.add_argument(
        "--keywords",
        nargs="+",
        default=None,
        help=(
            "Palavras-chave estratégicas (default: APEX_SCANNER_KEYWORDS ou "
            f"{', '.join(DEFAULT_KEYWORDS)})."
        ),
    )
    parser.add_argument(
        "--ufs",
        nargs="*",
        default=None,
        help="UFs para varredura /proposta (ex.: MG SP). Também: APEX_SYNC_UFS.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=3,
        help="Páginas por keyword (default: 3, teto DEEP_QUERY_MAX_PAGES).",
    )
    parser.add_argument(
        "--uf-max-pages",
        type=int,
        default=None,
        help="Páginas por UF no /proposta (default: min(max-pages, PROPOSTA_MAX_PAGES)).",
    )
    parser.add_argument(
        "--db-path",
        default="",
        help=f"Arquivo SQLite (default: {DB_PATH_ENV} ou var/bidding_cache.sqlite3).",
    )
    parser.add_argument(
        "--no-keywords",
        action="store_true",
        help="Não varre por keywords (só UFs).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )
    args = build_arg_parser().parse_args(argv)
    db_path = (args.db_path or "").strip() or None
    if db_path:
        os.environ[DB_PATH_ENV] = db_path
    keywords: Sequence[str] | None
    if args.no_keywords:
        keywords = ()
    else:
        keywords = args.keywords
    # ufs=None → resolve env; ufs=[] explícito na CLI com --ufs sem args = nenhuma UF
    ufs_arg = args.ufs
    report = sync_pncp_to_cache(
        keywords=keywords,
        ufs=ufs_arg,
        db_cache=BiddingDbCache(db_path) if db_path else None,
        max_pages=max(1, int(args.max_pages)),
        uf_max_pages=int(args.uf_max_pages) if args.uf_max_pages is not None else None,
    )
    print(
        f"upserted={report.upserted}\tfetched={report.fetched}\t"
        f"errors={len(report.errors)}\tdb={report.db_path}"
    )
    for err in report.errors:
        print(f"ERROR\t{err}", file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
