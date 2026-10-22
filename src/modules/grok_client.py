"""Cliente da API de chat da x.ai (Grok)."""

from __future__ import annotations

from typing import Any, Literal

import requests
from pydantic import BaseModel, ConfigDict, Field

from config.settings import get_settings

Role = Literal["system", "user", "assistant"]


class GrokError(RuntimeError):
    """A API da x.ai não devolveu uma conclusão utilizável."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GrokMessage(BaseModel):
    role: Role
    content: str


class GrokUsage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    reasoning_tokens: int = 0


class GrokCompletion(BaseModel):
    """Resposta normalizada. `raw` preserva o JSON completo da API."""

    model_config = ConfigDict(extra="ignore")

    id: str
    model: str
    text: str
    finish_reason: str | None = None
    usage: GrokUsage = Field(default_factory=GrokUsage)
    raw: dict[str, Any]


class GrokClient:
    """Chama `POST /v1/chat/completions` e devolve o texto mais o payload bruto."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 180.0,
    ) -> None:
        settings = get_settings()
        self._api_key = api_key if api_key is not None else settings.require_xai_api_key()
        self._model = model or settings.xai_model
        self._base_url = (base_url or settings.xai_base_url).rstrip("/")
        self._timeout = timeout

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_completion_tokens: int = 256,
    ) -> GrokCompletion:
        messages: list[GrokMessage] = []
        if system:
            messages.append(GrokMessage(role="system", content=system))
        messages.append(GrokMessage(role="user", content=prompt))
        return self.chat(messages, max_completion_tokens=max_completion_tokens)

    def chat(
        self,
        messages: list[GrokMessage],
        *,
        max_completion_tokens: int = 256,
    ) -> GrokCompletion:
        if max_completion_tokens < 1:
            raise GrokError("max_completion_tokens deve ser maior que zero.")
        payload = {
            "model": self._model,
            "messages": [message.model_dump() for message in messages],
            "stream": False,
            "max_completion_tokens": max_completion_tokens,
        }
        try:
            response = requests.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self._timeout,
            )
        except requests.Timeout as exc:
            raise GrokError("Tempo esgotado ao contatar a API da x.ai.") from exc
        except requests.RequestException as exc:
            raise GrokError("Falha de rede ao contatar a API da x.ai.") from exc

        body = self._decode(response)
        if response.status_code != 200:
            raise GrokError(
                self._api_message(body, response.status_code),
                status_code=response.status_code,
            )
        return self._parse(body)

    def _decode(self, response: requests.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise GrokError(
                f"A API da x.ai devolveu um corpo inválido (HTTP {response.status_code}).",
                status_code=response.status_code,
            ) from exc
        if not isinstance(body, dict):
            raise GrokError(
                f"A API da x.ai devolveu um JSON inesperado (HTTP {response.status_code}).",
                status_code=response.status_code,
            )
        return body

    def _api_message(self, body: dict[str, Any], status_code: int) -> str:
        error = body.get("error")
        detail = ""
        if isinstance(error, dict):
            detail = str(error.get("message") or error.get("code") or "").strip()
        elif isinstance(error, str):
            detail = error.strip()
        detail = self._redact(detail)
        if detail:
            return f"API da x.ai recusou a chamada (HTTP {status_code}): {detail}"
        return f"API da x.ai recusou a chamada (HTTP {status_code})."

    def _parse(self, body: dict[str, Any]) -> GrokCompletion:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise GrokError("A API da x.ai não devolveu escolhas.")
        first = choices[0]
        if not isinstance(first, dict):
            raise GrokError("A API da x.ai devolveu uma escolha inválida.")
        message = first.get("message")
        if not isinstance(message, dict):
            raise GrokError("A API da x.ai não devolveu a mensagem do assistente.")
        content = message.get("content")
        text = content.strip() if isinstance(content, str) else ""
        usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        details = usage_raw.get("completion_tokens_details")
        reasoning_tokens = 0
        if isinstance(details, dict):
            reasoning_tokens = int(details.get("reasoning_tokens") or 0)
        usage = GrokUsage(
            prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
            completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            total_tokens=int(usage_raw.get("total_tokens") or 0),
            reasoning_tokens=reasoning_tokens,
        )
        completion_id = str(body.get("id") or "")
        model = str(body.get("model") or self._model)
        if not completion_id:
            raise GrokError("A API da x.ai não devolveu o identificador da conclusão.")
        return GrokCompletion(
            id=completion_id,
            model=model,
            text=text,
            finish_reason=first.get("finish_reason"),
            usage=usage,
            raw=body,
        )

    def _redact(self, text: str) -> str:
        if not text or not self._api_key:
            return text
        return text.replace(self._api_key, "[REDACTED]")
