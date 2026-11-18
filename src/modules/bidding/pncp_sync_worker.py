"""Worker CLI/cron: varre o PNCP e persiste avisos no SQLite local (sem fallback sim).

Hardening:
- retries com backoff exponencial por keyword/UF
- upsert transacional por lote (não corrompe o DB se um termo falhar)
- lockfile single-flight (evita crons sobrepostos)
- purge TTL opcional ao final (`--purge` / `APEX_SYNC_PURGE=1`)
- timeout HTTP do cliente = 30s (documentado; sobrescrevível via PncpClient)
"""

from __future__ import annotations

import argparse
import atexit
import logging
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator, Sequence

from src.modules.bidding.auto_scanner import DEFAULT_KEYWORDS, resolve_keywords
from src.modules.bidding.db_cache import (
    DB_PATH_ENV,
    BiddingDbCache,
    cache_ttl_days,
)
from src.modules.bidding.pncp_client import (
    BRASILIA,
    BRAZIL_UFS,
    DEEP_QUERY_MAX_PAGES,
    DEFAULT_HTTP_TIMEOUT,
    PROPOSTA_MAX_PAGES,
    BiddingNotice,
    PncpClient,
    PncpError,
    PncpRateLimitError,
)

LOGGER = logging.getLogger("src.modules.bidding.pncp_sync_worker")

LOCK_ENV = "APEX_SYNC_LOCK_PATH"
DEFAULT_LOCK_RELATIVE = Path("var") / "pncp_sync.lock"
MAX_RETRIES = 3
BACKOFF_BASE_SECONDS = 1.5
BACKOFF_CAP_SECONDS = 30.0


@dataclass
class SyncReport:
    """Resultado agregado de uma sincronização."""

    keywords: tuple[str, ...] = ()
    ufs: tuple[str, ...] = ()
    fetched: int = 0
    upserted: int = 0
    errors: list[str] = field(default_factory=list)
    retries: int = 0
    purged: int = 0
    skipped_lock: bool = False
    db_path: str = ""
    http_timeout: float = DEFAULT_HTTP_TIMEOUT

    @property
    def ok(self) -> bool:
        return not self.errors and not self.skipped_lock


def resolve_ufs(raw: Sequence[str] | None = None) -> tuple[str, ...]:
    """UFs a varrer; `()` explícito = nenhuma; `None` consulta `APEX_SYNC_UFS`.

    Tokens nacionais (`BR`, `BRASIL`, `ALL`, `*`) expandem para as 27 UFs.
    """
    if raw is None:
        env = (os.getenv("APEX_SYNC_UFS") or "").strip()
        if env:
            raw = [p.strip() for p in env.replace(";", ",").split(",")]
        else:
            return ()
    cleaned: list[str] = []
    for part in raw:
        uf = (part or "").strip().upper()
        if not uf:
            continue
        if uf in ("ALL", "*", "BR", "BRASIL", "NATIONAL"):
            return tuple(BRAZIL_UFS)
        if uf not in BRAZIL_UFS:
            LOGGER.warning("pncp_sync.skip_invalid_uf uf=%s", uf)
            continue
        if uf not in cleaned:
            cleaned.append(uf)
    return tuple(cleaned)


def default_lock_path() -> Path:
    configured = (os.getenv(LOCK_ENV) or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    project = Path.cwd() / DEFAULT_LOCK_RELATIVE
    try:
        project.parent.mkdir(parents=True, exist_ok=True)
        return project.resolve()
    except OSError:
        fallback = Path(os.getenv("TMPDIR") or "/tmp") / "apex-pncp-sync.lock"
        return fallback.resolve()


@contextmanager
def sync_lock(
    lock_path: Path | None = None,
    *,
    enabled: bool = True,
) -> Iterator[bool]:
    """Single-flight via lockfile exclusivo. Yields True se adquiriu o lock."""
    if not enabled:
        yield True
        return
    path = lock_path or default_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd: int | None = None
    acquired = False
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.write(fd, f"{os.getpid()}\n{datetime.now(BRASILIA).isoformat()}\n".encode())
        acquired = True

        def _cleanup() -> None:
            try:
                if fd is not None:
                    os.close(fd)
            except OSError:
                pass
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        atexit.register(_cleanup)
        yield True
    except FileExistsError:
        # Stale lock: se o PID não existe mais, remove e tenta de novo uma vez.
        if _stale_lock(path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                os.write(
                    fd,
                    f"{os.getpid()}\n{datetime.now(BRASILIA).isoformat()}\n".encode(),
                )
                acquired = True
                yield True
            except FileExistsError:
                LOGGER.warning("pncp_sync.lock_busy path=%s", path)
                yield False
        else:
            LOGGER.warning("pncp_sync.lock_busy path=%s", path)
            yield False
    finally:
        if acquired and fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _stale_lock(path: Path) -> bool:
    try:
        content = path.read_text(encoding="utf-8").strip().splitlines()
        if not content:
            return True
        pid = int(content[0].strip())
    except (OSError, ValueError):
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _call_with_retries(
    label: str,
    fn,
    *,
    max_retries: int = MAX_RETRIES,
    report: SyncReport | None = None,
):
    """Executa `fn` com backoff exponencial; re-raise após esgotar tentativas."""
    attempt = 0
    last_exc: BaseException | None = None
    while attempt <= max_retries:
        try:
            return fn()
        except PncpRateLimitError as exc:
            last_exc = exc
            delay = min(
                BACKOFF_CAP_SECONDS,
                BACKOFF_BASE_SECONDS * (2**attempt),
            )
            retry_after = getattr(exc, "retry_after", None)
            if isinstance(retry_after, (int, float)) and retry_after > 0:
                delay = max(delay, float(retry_after))
            LOGGER.warning(
                "pncp_sync.retry label=%s attempt=%s delay=%.1fs error=%s",
                label,
                attempt + 1,
                delay,
                exc,
            )
            if report is not None:
                report.retries += 1
            _retry_sleep(delay)
            attempt += 1
        except PncpError as exc:
            last_exc = exc
            # Erros transitórios de rede/timeout: retry; 4xx permanentes: fail fast.
            status = getattr(exc, "status_code", None)
            transient = status is None or (
                isinstance(status, int) and (status >= 500 or status == 429)
            )
            message = str(exc).casefold()
            if not transient and "tempo esgotado" not in message and "conexão" not in message:
                raise
            delay = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2**attempt))
            LOGGER.warning(
                "pncp_sync.retry label=%s attempt=%s delay=%.1fs error=%s",
                label,
                attempt + 1,
                delay,
                exc,
            )
            if report is not None:
                report.retries += 1
            _retry_sleep(delay)
            attempt += 1
        except Exception as exc:
            last_exc = exc
            delay = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * (2**attempt))
            LOGGER.warning(
                "pncp_sync.retry_unexpected label=%s attempt=%s delay=%.1fs error=%s",
                label,
                attempt + 1,
                delay,
                exc,
            )
            if report is not None:
                report.retries += 1
            _retry_sleep(delay)
            attempt += 1
    assert last_exc is not None
    raise last_exc


def _retry_sleep(delay: float) -> None:
    """Backoff sleep; skipped when `APEX_SYNC_FAST_RETRY=1` (unit tests)."""
    flag = (os.getenv("APEX_SYNC_FAST_RETRY") or "").strip().casefold()
    if flag in ("1", "true", "yes", "on"):
        return
    if delay > 0:
        time.sleep(delay)


def sync_pncp_to_cache(
    *,
    keywords: Sequence[str] | None = None,
    ufs: Sequence[str] | None = None,
    pncp_client: PncpClient | None = None,
    db_cache: BiddingDbCache | None = None,
    max_pages: int = 3,
    uf_max_pages: int | None = None,
    purge: bool | None = None,
    use_lock: bool = True,
    lock_path: Path | None = None,
    max_retries: int = MAX_RETRIES,
) -> SyncReport:
    """Busca PNCP ao vivo (timeout 30s do cliente) e faz upsert no SQLite.

    Produção: **sem** fallback silencioso para `sim`. Falhas por keyword/UF
    entram em `errors` e o worker continua. Upserts são por lote parcial
    (transação SQLAlchemy) para não perder progresso.
    """
    # keywords=() explícito = sem termos; None = defaults/env.
    if keywords is not None and len(tuple(keywords)) == 0:
        terms: tuple[str, ...] = ()
    else:
        terms = resolve_keywords(keywords)
    uf_list = resolve_ufs(ufs)
    client = pncp_client or PncpClient(use_cache=True)
    cache = db_cache or BiddingDbCache()
    report = SyncReport(
        keywords=terms,
        ufs=uf_list,
        db_path=str(cache.db_path),
        http_timeout=float(getattr(client, "_timeout", DEFAULT_HTTP_TIMEOUT)),
    )
    pages = max(1, int(max_pages))
    uf_pages = max(
        1,
        int(uf_max_pages if uf_max_pages is not None else min(pages, PROPOSTA_MAX_PAGES)),
    )

    do_purge = purge
    if do_purge is None:
        flag = (os.getenv("APEX_SYNC_PURGE") or "").strip().casefold()
        do_purge = flag in ("1", "true", "yes", "on")

    with sync_lock(lock_path, enabled=use_lock) as acquired:
        if not acquired:
            report.skipped_lock = True
            report.errors.append("sync já em execução (lockfile)")
            return report
        return _run_sync(
            report=report,
            terms=terms,
            uf_list=uf_list,
            client=client,
            cache=cache,
            pages=pages,
            uf_pages=uf_pages,
            do_purge=bool(do_purge),
            max_retries=max_retries,
        )


def _run_sync(
    *,
    report: SyncReport,
    terms: tuple[str, ...],
    uf_list: tuple[str, ...],
    client: PncpClient,
    cache: BiddingDbCache,
    pages: int,
    uf_pages: int,
    do_purge: bool,
    max_retries: int,
) -> SyncReport:
    seen: set[str] = set()

    def _upsert_unique(items: Sequence[BiddingNotice]) -> int:
        batch: list[BiddingNotice] = []
        for notice in items:
            key = (notice.control_number or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            batch.append(notice)
        if not batch:
            return 0
        try:
            return cache.upsert_notices(batch)
        except Exception as exc:
            msg = f"upsert: {exc}"
            LOGGER.exception("pncp_sync.upsert_failed")
            report.errors.append(msg)
            return 0

    for keyword in terms:
        try:
            scan = _call_with_retries(
                f"keyword={keyword}",
                lambda kw=keyword: client.buscar_periodo(
                    kw,
                    data_inicio=None,
                    data_fim=None,
                    max_pages=min(pages, DEEP_QUERY_MAX_PAGES),
                    somente_ativas=True,
                ),
                max_retries=max_retries,
                report=report,
            )
            report.fetched += len(scan.items)
            report.upserted += _upsert_unique(scan.items)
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
            data_final = (
                datetime.now(BRASILIA).date() + timedelta(days=60)
            ).strftime("%Y%m%d")

            def _fetch(uf_code: str = uf, end: str = data_final):
                return client.consultar_periodo(
                    end,
                    q="",
                    uf=uf_code,
                    max_pages=uf_pages,
                )

            scan = _call_with_retries(
                f"uf={uf}",
                _fetch,
                max_retries=max_retries,
                report=report,
            )
            report.fetched += len(scan.items)
            report.upserted += _upsert_unique(scan.items)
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

    if do_purge:
        try:
            result = cache.purge_expired_notices(ttl_days=cache_ttl_days())
            report.purged = int(result.get("deleted") or 0)
        except Exception as exc:
            msg = f"purge: {exc}"
            LOGGER.exception("pncp_sync.purge_failed")
            report.errors.append(msg)

    LOGGER.info(
        "pncp_sync.done fetched=%s unique=%s upserted=%s purged=%s retries=%s "
        "errors=%s timeout=%.0fs db=%s",
        report.fetched,
        len(seen),
        report.upserted,
        report.purged,
        report.retries,
        len(report.errors),
        report.http_timeout,
        report.db_path,
    )
    try:
        from src.modules.bidding.ops_desk import record_sync_status

        record_sync_status(
            ok=report.ok,
            upserted=report.upserted,
            message="; ".join(report.errors) or "Sincronização concluída.",
            db_path=report.db_path or None,
        )
    except Exception:
        LOGGER.debug("pncp_sync.status_write_failed", exc_info=True)
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.modules.bidding.pncp_sync_worker",
        description=(
            "Sincroniza avisos PNCP (live, timeout "
            f"{int(DEFAULT_HTTP_TIMEOUT)}s) para o SQLite local "
            f"({DB_PATH_ENV}). Alimenta o dashboard para respostas <50ms. "
            "Retries com backoff; lockfile anti-overlap; "
            f"TTL purge via --purge / APEX_SYNC_PURGE (dias: APEX_CACHE_TTL_DAYS)."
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
        help=(
            "UFs para varredura /proposta (ex.: MG SP). "
            "Tokens BR/ALL = 27 UFs. Também: APEX_SYNC_UFS."
        ),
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
    parser.add_argument(
        "--purge",
        action="store_true",
        help="Purge TTL de avisos órfãos ao final (protege favoritas/pipeline).",
    )
    parser.add_argument(
        "--no-lock",
        action="store_true",
        help="Desativa lockfile single-flight (não recomendado em cron).",
    )
    parser.add_argument(
        "--lock-path",
        default="",
        help=f"Caminho do lockfile (default: {LOCK_ENV} ou var/pncp_sync.lock).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=MAX_RETRIES,
        help=f"Retries com backoff por keyword/UF (default: {MAX_RETRIES}).",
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
    lock = (args.lock_path or "").strip() or None
    report = sync_pncp_to_cache(
        keywords=keywords,
        ufs=ufs_arg,
        db_cache=BiddingDbCache(db_path) if db_path else None,
        max_pages=max(1, int(args.max_pages)),
        uf_max_pages=int(args.uf_max_pages) if args.uf_max_pages is not None else None,
        purge=True if args.purge else None,
        use_lock=not args.no_lock,
        lock_path=Path(lock) if lock else None,
        max_retries=max(0, int(args.max_retries)),
    )
    print(
        f"upserted={report.upserted}\tfetched={report.fetched}\t"
        f"purged={report.purged}\tretries={report.retries}\t"
        f"errors={len(report.errors)}\ttimeout={report.http_timeout:.0f}s\t"
        f"db={report.db_path}"
    )
    for err in report.errors:
        print(f"ERROR\t{err}", file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
