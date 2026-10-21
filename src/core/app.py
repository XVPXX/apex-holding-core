"""Testes de integração da Apex Holding: Slack e Grok."""

from __future__ import annotations

import json
import logging
import sys

from config.settings import SettingsError, get_settings
from src.modules.grok_client import GrokClient, GrokError
from src.utils.slack import SlackLevel, SlackNotifier, SlackNotifyError

LOGGER = logging.getLogger("src.core.app")


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )


def run_slack_test() -> bool:
    """Envia o alerta de inicialização e registra o resultado."""
    LOGGER.info("slack.start")
    try:
        SlackNotifier().send_status(
            title="Inicialização do sistema",
            message=(
                "Infraestrutura base da Apex Holding operacional. "
                "Configuração centralizada, notificador Slack e cliente Grok ativos."
            ),
            level=SlackLevel.SUCCESS,
        )
    except (SettingsError, SlackNotifyError) as exc:
        LOGGER.error("slack.failed error=%s", exc)
        return False
    LOGGER.info("slack.ok delivery=accepted")
    return True


def run_grok_test() -> bool:
    """Chama a API da x.ai e registra o payload completo da resposta."""
    settings = get_settings()
    prompt = "Responda em uma frase confirmando que o canal técnico da Apex Holding está operacional."
    system = "Você é o canal técnico da Apex Holding. Seja breve e direto."
    LOGGER.info(
        "grok.start model=%s base_url=%s system=%s prompt=%s",
        settings.xai_model,
        settings.xai_base_url,
        system,
        prompt,
    )
    try:
        completion = GrokClient().complete(prompt, system=system)
    except (SettingsError, GrokError) as exc:
        status = getattr(exc, "status_code", None)
        LOGGER.error("grok.failed status=%s error=%s", status, exc)
        return False

    LOGGER.info(
        "grok.ok id=%s model=%s finish_reason=%s prompt_tokens=%s completion_tokens=%s reasoning_tokens=%s total_tokens=%s",
        completion.id,
        completion.model,
        completion.finish_reason,
        completion.usage.prompt_tokens,
        completion.usage.completion_tokens,
        completion.usage.reasoning_tokens,
        completion.usage.total_tokens,
    )
    LOGGER.info("grok.text %s", completion.text)
    LOGGER.info(
        "grok.raw %s",
        json.dumps(completion.raw, ensure_ascii=False, separators=(",", ":")),
    )
    return True


def main() -> int:
    _configure_logging()
    LOGGER.info("app.start entry=src.core.app")
    slack_ok = run_slack_test()
    grok_ok = run_grok_test()
    LOGGER.info(
        "app.summary slack=%s grok=%s",
        "ok" if slack_ok else "failed",
        "ok" if grok_ok else "failed",
    )
    return 0 if slack_ok and grok_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
