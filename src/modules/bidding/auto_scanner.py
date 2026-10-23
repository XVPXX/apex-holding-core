"""Worker CLI/cron: varre o PNCP por palavras-chave e alerta no Slack se margem > 20%."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable, Sequence

from src.modules.bidding.dashboard import default_date_window
from src.modules.bidding.market_matcher import (
    ArbitrationPanel,
    VIABILITY_HIGH_PCT,
    build_arbitration_panel,
)
from src.modules.bidding.pncp_client import BiddingNotice, PncpClient, PncpError
from src.modules.bidding.slack_notifier import (
    SlackDispatchResult,
    dispatch_opportunity_to_slack,
)

LOGGER = logging.getLogger("src.modules.bidding.auto_scanner")

# Palavras-chave estratégicas padrão (multisector / TI comercial).
DEFAULT_KEYWORDS: tuple[str, ...] = (
    "notebook",
    "computador",
    "impressora",
    "nobreak",
    "servidor",
    "software",
)

# Alerta quando margem bruta estimada é estritamente maior que este percentual.
MARGIN_ALERT_THRESHOLD_PCT = VIABILITY_HIGH_PCT  # 20

Dispatcher = Callable[..., SlackDispatchResult]


@dataclass(frozen=True)
class ScanHit:
    """Oportunidade com margem acima do limiar de alerta."""

    notice: BiddingNotice
    panel: ArbitrationPanel
    keyword: str
    dispatched: bool = False
    dispatch_error: str | None = None


@dataclass
class ScanReport:
    """Resultado agregado de uma execução do scanner."""

    keywords: tuple[str, ...] = ()
    scanned: int = 0
    evaluated: int = 0
    hits: list[ScanHit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def alerted(self) -> int:
        return sum(1 for hit in self.hits if hit.dispatched)


def margin_exceeds_threshold(
    margin_pct: Decimal | None,
    *,
    threshold: Decimal = MARGIN_ALERT_THRESHOLD_PCT,
) -> bool:
    """True quando a margem estimada é estritamente maior que o limiar (> 20%)."""
    if margin_pct is None:
        return False
    return margin_pct > threshold


def resolve_keywords(raw: Sequence[str] | None = None) -> tuple[str, ...]:
    """Resolve keywords da CLI/env; fallback para o conjunto estratégico padrão."""
    if raw:
        cleaned = tuple(part.strip() for part in raw if part and part.strip())
        if cleaned:
            return cleaned
    env = (os.getenv("APEX_SCANNER_KEYWORDS") or "").strip()
    if env:
        parts = tuple(p.strip() for p in env.split(",") if p.strip())
        if parts:
            return parts
    return DEFAULT_KEYWORDS


def scan_and_alert(
    *,
    keywords: Sequence[str] | None = None,
    pncp_client: PncpClient | None = None,
    dispatcher: Dispatcher | None = None,
    public_base_url: str | None = None,
    uf: str | None = None,
    max_pages: int = 2,
    dry_run: bool = False,
    threshold: Decimal = MARGIN_ALERT_THRESHOLD_PCT,
) -> ScanReport:
    """Varre o PNCP, estima margem via catálogo e despacha Slack se margem > limiar."""
    terms = resolve_keywords(keywords)
    client = pncp_client or PncpClient()
    send = dispatcher or dispatch_opportunity_to_slack
    base = (public_base_url or os.getenv("APEX_PUBLIC_BASE_URL") or "").strip() or None
    _, data_final = default_date_window()
    report = ScanReport(keywords=terms)
    seen: set[str] = set()

    for keyword in terms:
        try:
            scan = client.buscar_periodo(
                keyword,
                uf=uf or None,
                data_fim=data_final,
                max_pages=max_pages,
                somente_ativas=True,
            )
        except PncpError as exc:
            message = f"keyword={keyword!r}: {exc}"
            LOGGER.warning("auto_scanner.pncp_error %s", message)
            report.errors.append(message)
            continue

        report.scanned += scan.pages_read
        for notice in scan.items:
            control = (notice.control_number or "").strip()
            if not control or control in seen:
                continue
            seen.add(control)
            report.evaluated += 1
            panel = build_arbitration_panel(notice)
            if not margin_exceeds_threshold(
                panel.estimated_gross_margin_pct,
                threshold=threshold,
            ):
                continue

            hit = ScanHit(notice=notice, panel=panel, keyword=keyword)
            if dry_run:
                report.hits.append(hit)
                LOGGER.info(
                    "auto_scanner.dry_hit control=%s margin=%s keyword=%s",
                    control,
                    panel.estimated_gross_margin_pct,
                    keyword,
                )
                continue

            result = send(
                notice,
                panel=panel,
                public_base_url=base,
            )
            report.hits.append(
                ScanHit(
                    notice=notice,
                    panel=panel,
                    keyword=keyword,
                    dispatched=bool(result.ok and result.notified),
                    dispatch_error=None if result.ok else result.error,
                )
            )
            if result.ok and result.notified:
                LOGGER.info(
                    "auto_scanner.alerted control=%s margin=%s",
                    control,
                    panel.estimated_gross_margin_pct,
                )
            else:
                LOGGER.warning(
                    "auto_scanner.dispatch_failed control=%s error=%s",
                    control,
                    result.error,
                )

    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.modules.bidding.auto_scanner",
        description=(
            "Varre o PNCP por palavras-chave estratégicas, estima margem "
            "(catálogo market_matcher) e envia alerta Slack quando margem > 20%."
        ),
    )
    parser.add_argument(
        "--keywords",
        nargs="+",
        default=None,
        help="Palavras-chave (default: APEX_SCANNER_KEYWORDS ou conjunto estratégico).",
    )
    parser.add_argument("--uf", default="", help="Filtro opcional de UF (ex.: SP).")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=2,
        help="Páginas PNCP por keyword (default: 2).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Avalia margens sem despachar ao Slack.",
    )
    parser.add_argument(
        "--threshold",
        type=str,
        default=str(MARGIN_ALERT_THRESHOLD_PCT),
        help="Limiar de margem %% (alerta se estritamente maior; default: 20).",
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
    try:
        threshold = Decimal(str(args.threshold))
    except Exception:
        LOGGER.error("auto_scanner.invalid_threshold value=%s", args.threshold)
        return 2

    report = scan_and_alert(
        keywords=args.keywords,
        uf=(args.uf or "").strip() or None,
        max_pages=max(1, int(args.max_pages)),
        dry_run=bool(args.dry_run),
        threshold=threshold,
    )
    LOGGER.info(
        "auto_scanner.done keywords=%s scanned_pages=%s evaluated=%s hits=%s alerted=%s errors=%s",
        len(report.keywords),
        report.scanned,
        report.evaluated,
        len(report.hits),
        report.alerted,
        len(report.errors),
    )
    for hit in report.hits:
        margin = hit.panel.estimated_gross_margin_pct
        print(
            f"{hit.notice.control_number}\t{margin}%\t{hit.keyword}\t"
            f"{'ok' if hit.dispatched else ('dry' if args.dry_run else 'fail')}"
        )
    return 0 if not report.errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
