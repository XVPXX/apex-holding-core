"""Despacho de oportunidades de licitação para o Slack (webhook)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable
from urllib.parse import urljoin

import requests
from pydantic import BaseModel, ConfigDict

from config.settings import SettingsError, get_settings
from src.modules.bidding.market_matcher import ArbitrationPanel, build_arbitration_panel
from src.modules.bidding.pncp_client import BiddingNotice
from src.utils.slack import SlackLevel, SlackNotifier, SlackNotifyError

WebhookPoster = Callable[[str, dict[str, Any]], None]


class SlackDispatchResult(BaseModel):
    """Resultado do despacho de uma oportunidade para o Slack."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    notified: bool = False
    error: str | None = None
    control_number: str = ""


def format_opportunity_summary(
    notice: BiddingNotice,
    *,
    panel: ArbitrationPanel | None = None,
    detail_url: str = "",
) -> str:
    """Texto mrkdwn com link, valor, margem e prazos."""
    arbitration = panel or build_arbitration_panel(notice)
    value = _money(notice.estimated_value)
    margin = (
        f"{arbitration.estimated_gross_margin_pct}%"
        if arbitration.estimated_gross_margin_pct is not None
        else "não calculada"
    )
    cost = _money(arbitration.estimated_acquisition_cost)
    close_at = (
        notice.proposal_close_at.isoformat(timespec="minutes")
        if notice.proposal_close_at
        else "não informado"
    )
    open_at = (
        notice.proposal_open_at.isoformat(timespec="minutes")
        if notice.proposal_open_at
        else "não informado"
    )
    link = detail_url or notice.source_url or "(sem link)"
    lines = [
        f"*Controle:* `{notice.control_number or '—'}`",
        f"*Órgão:* {notice.agency_name or 'não informado'} / {notice.uf or '—'}",
        f"*Link:* {link}",
        f"*Valor total do edital:* {value}",
        f"*Custo estimado de aquisição:* {cost}",
        f"*Margem bruta estimada:* {margin}",
        f"*Viabilidade:* {arbitration.viability_label}",
        f"*Abertura:* {open_at}",
        f"*Encerramento:* {close_at}",
    ]
    if notice.object_text:
        clipped = " ".join(notice.object_text.split())
        if len(clipped) > 220:
            clipped = clipped[:219] + "…"
        lines.append(f"*Objeto:* {clipped}")
    return "\n".join(lines)


def resolve_detail_url(
    notice: BiddingNotice,
    *,
    public_base_url: str | None = None,
) -> str:
    """Monta URL pública da página de detalhe quando houver base configurada."""
    control = (notice.control_number or "").strip()
    if not control:
        return notice.source_url or ""
    base = (public_base_url or "").strip().rstrip("/")
    if not base:
        return notice.source_url or ""
    return urljoin(base + "/", f"bidding/{control}")


def dispatch_opportunity_to_slack(
    notice: BiddingNotice,
    *,
    panel: ArbitrationPanel | None = None,
    public_base_url: str | None = None,
    webhook_url: str | None = None,
    poster: WebhookPoster | None = None,
    timeout: float = 10.0,
) -> SlackDispatchResult:
    """Envia resumo formatado ao webhook. Falha graciosa se o webhook estiver ausente."""
    control = notice.control_number or ""
    url = webhook_url
    if url is None:
        try:
            settings = get_settings()
        except SettingsError as exc:
            return SlackDispatchResult(
                ok=False,
                notified=False,
                error=str(exc),
                control_number=control,
            )
        if settings.slack_webhook_url is None:
            return SlackDispatchResult(
                ok=False,
                notified=False,
                error="SLACK_WEBHOOK_URL não está definida no ambiente.",
                control_number=control,
            )
        url = settings.slack_webhook_url.get_secret_value()

    detail_url = resolve_detail_url(notice, public_base_url=public_base_url)
    body = format_opportunity_summary(notice, panel=panel, detail_url=detail_url)
    title = "Oportunidade PNCP"

    try:
        if poster is not None:
            payload = _blocks_payload(title=title, body=body)
            poster(url, payload)
        else:
            SlackNotifier(webhook_url=url, timeout=timeout).send_status(
                title,
                body,
                level=SlackLevel.SUCCESS,
            )
    except SlackNotifyError as exc:
        return SlackDispatchResult(
            ok=False,
            notified=False,
            error=str(exc),
            control_number=control,
        )
    except requests.RequestException as exc:
        return SlackDispatchResult(
            ok=False,
            notified=False,
            error=f"Falha de rede ao contatar o Slack: {exc}",
            control_number=control,
        )

    return SlackDispatchResult(
        ok=True,
        notified=True,
        control_number=control,
    )


def _blocks_payload(*, title: str, body: str) -> dict[str, Any]:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header = f"Apex Holding — {title}"[:150]
    return {
        "text": f"Apex Holding | {title}: {body} ({stamp})",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": header, "emoji": True},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": body},
            },
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"*Nível:* `success`  |  {stamp}",
                    }
                ],
            },
        ],
    }


def _money(value: Decimal | None) -> str:
    if value is None:
        return "não informado"
    return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
