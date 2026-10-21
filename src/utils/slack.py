"""Notificações para o Slack via incoming webhook."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

import requests

from config.settings import get_settings


class SlackLevel(str, Enum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class SlackNotifyError(RuntimeError):
    """O Slack não recebeu a notificação."""


_MARK = {
    SlackLevel.INFO: ":information_source:",
    SlackLevel.SUCCESS: ":white_check_mark:",
    SlackLevel.WARNING: ":warning:",
    SlackLevel.ERROR: ":rotating_light:",
}


class SlackNotifier:
    """Envia mensagens de status e erros formatados para o webhook configurado."""

    def __init__(self, webhook_url: str | None = None, timeout: float = 10.0) -> None:
        if webhook_url is None:
            webhook_url = get_settings().slack_webhook_url.get_secret_value()
        self._webhook_url = webhook_url
        self._timeout = timeout

    def send_status(
        self,
        title: str,
        message: str,
        *,
        level: SlackLevel = SlackLevel.INFO,
    ) -> None:
        self._post(self._payload(title=title, body=message, level=level))

    def send_error(
        self,
        title: str,
        error: BaseException | str,
        *,
        context: str | None = None,
    ) -> None:
        if isinstance(error, BaseException):
            detail = f"`{type(error).__name__}`: {error}"
        else:
            detail = str(error)
        body = detail if not context else f"{detail}\n*Contexto:* {context}"
        self._post(self._payload(title=title, body=body, level=SlackLevel.ERROR))

    def _payload(self, title: str, body: str, level: SlackLevel) -> dict[str, Any]:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        mark = _MARK[level]
        header = f"Apex Holding — {title}"[:150]
        fallback = f"{mark} Apex Holding | {title}: {body} ({stamp})"
        return {
            "text": fallback,
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": header, "emoji": True},
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"{mark} {body}"},
                },
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": f"*Nível:* `{level.value}`  |  {stamp}",
                        }
                    ],
                },
            ],
        }

    def _post(self, payload: dict[str, Any]) -> None:
        try:
            response = requests.post(
                self._webhook_url,
                json=payload,
                timeout=self._timeout,
                headers={"Content-Type": "application/json"},
            )
        except requests.Timeout as exc:
            raise SlackNotifyError("Tempo esgotado ao contatar o Slack.") from exc
        except requests.RequestException as exc:
            raise SlackNotifyError("Falha de rede ao contatar o Slack.") from exc

        if response.status_code != 200 or response.text.strip() != "ok":
            raise SlackNotifyError(
                f"Slack recusou a notificação (HTTP {response.status_code})."
            )
