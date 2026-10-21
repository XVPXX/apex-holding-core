"""Leitura centralizada das variáveis de ambiente."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, SecretStr

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_XAI_MODEL = "grok-4.7"
DEFAULT_XAI_BASE_URL = "https://api.x.ai/v1"


class SettingsError(RuntimeError):
    """Configuração obrigatória ausente ou inválida."""


class Settings(BaseModel):
    """Segredos carregados do ambiente. Valores não são expostos em logs."""

    model_config = ConfigDict(frozen=True)

    xai_api_key: SecretStr | None = None
    slack_webhook_url: SecretStr | None = None
    xai_model: str = DEFAULT_XAI_MODEL
    xai_base_url: str = DEFAULT_XAI_BASE_URL

    def require_xai_api_key(self) -> str:
        if self.xai_api_key is None:
            raise SettingsError("XAI_API_KEY não está definida no ambiente.")
        return self.xai_api_key.get_secret_value()

    def require_slack_webhook_url(self) -> str:
        if self.slack_webhook_url is None:
            raise SettingsError("SLACK_WEBHOOK_URL não está definida no ambiente.")
        return self.slack_webhook_url.get_secret_value()


def _optional_secret(name: str, value: str | None) -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    return cleaned


def _https_url(name: str, value: str | None, *, default: str | None = None) -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return default
    if not cleaned.startswith("https://"):
        raise SettingsError(f"{name} deve ser uma URL HTTPS.")
    return cleaned.rstrip("/")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Carrega `.env` na raiz do projeto sem imprimir segredos."""
    load_dotenv(ENV_PATH, override=False)
    try:
        return Settings(
            xai_api_key=_optional_secret("XAI_API_KEY", os.getenv("XAI_API_KEY")),
            slack_webhook_url=_https_url("SLACK_WEBHOOK_URL", os.getenv("SLACK_WEBHOOK_URL")),
            xai_model=(os.getenv("XAI_MODEL") or DEFAULT_XAI_MODEL).strip() or DEFAULT_XAI_MODEL,
            xai_base_url=_https_url(
                "XAI_BASE_URL",
                os.getenv("XAI_BASE_URL"),
                default=DEFAULT_XAI_BASE_URL,
            )
            or DEFAULT_XAI_BASE_URL,
        )
    except SettingsError:
        raise
    except Exception as exc:
        raise SettingsError("Falha ao validar a configuração de ambiente.") from exc
