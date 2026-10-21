"""Leitura centralizada das variáveis de ambiente."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, SecretStr

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"


class SettingsError(RuntimeError):
    """Configuração obrigatória ausente ou inválida."""


class Settings(BaseModel):
    """Segredos carregados do ambiente. Valores não são expostos em logs."""

    model_config = ConfigDict(frozen=True)

    xai_api_key: SecretStr
    slack_webhook_url: SecretStr


def _require_https(name: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned.startswith("https://"):
        raise SettingsError(f"{name} deve ser uma URL HTTPS.")
    return cleaned


def _require_secret(name: str, value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise SettingsError(f"{name} não está definida no ambiente.")
    return cleaned


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Carrega `.env` na raiz do projeto e valida as chaves obrigatórias."""
    load_dotenv(ENV_PATH, override=False)
    try:
        return Settings(
            xai_api_key=_require_secret("XAI_API_KEY", os.getenv("XAI_API_KEY")),
            slack_webhook_url=_require_https(
                "SLACK_WEBHOOK_URL",
                _require_secret("SLACK_WEBHOOK_URL", os.getenv("SLACK_WEBHOOK_URL")),
            ),
        )
    except SettingsError:
        raise
    except Exception as exc:
        raise SettingsError("Falha ao validar a configuração de ambiente.") from exc
