"""Teste de integração: alerta de inicialização da Apex Holding no Slack."""

from __future__ import annotations

import sys

from config.settings import SettingsError
from src.utils.slack import SlackLevel, SlackNotifier, SlackNotifyError


def main() -> int:
    try:
        SlackNotifier().send_status(
            title="Inicialização do sistema",
            message=(
                "Infraestrutura base da Apex Holding operacional. "
                "Configuração centralizada e notificador Slack ativos."
            ),
            level=SlackLevel.SUCCESS,
        )
    except (SettingsError, SlackNotifyError) as exc:
        print(f"Falha no teste de integração: {exc}", file=sys.stderr)
        return 1

    print("Alerta de inicialização enviado ao Slack.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
