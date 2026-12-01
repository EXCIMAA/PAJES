"""Provider adapters — unified interface over multiple AI providers.

Phase 1 supports Ollama and Gemini. OpenAI and Anthropic slots exist in the
registry but their adapters use the same minimal generation contract.
Adapters never receive or return secrets: the caller passes a resolved API
key explicitly and adapters must not log it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import requests

from app.core.config import settings

logger = logging.getLogger("pajes.ai")

REQUEST_TIMEOUT = settings.ai_request_timeout_seconds


@dataclass
class GenerationResult:
    text: str
    model_key: str
    provider: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw_status: int | None = None


@dataclass
class ConnectivityResult:
    ok: bool
    detail: str
    models: list[str] = field(default_factory=list)


class ProviderError(Exception):
    """Raised when a provider call fails. Never includes secrets."""


class OllamaAdapter:
    provider_type = "ollama"

    def generate(self, *, base_url: str, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None) -> GenerationResult:
        try:
            response = requests.post(
                f"{(base_url or settings.ai_ollama_base_url).rstrip('/')}/api/generate",
                json={
                    "model": model_key,
                    "prompt": prompt,
                    "system": system_prompt,
                    "stream": False,
                },
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            return GenerationResult(
                text=data.get("response", ""),
                model_key=model_key,
                provider=self.provider_type,
            )
        except requests.RequestException as exc:
            logger.warning("Ollama generation failed: %s", type(exc).__name__)
            raise ProviderError("Ollama request failed") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        url = f"{(base_url or settings.ai_ollama_base_url).rstrip('/')}/api/tags"
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
            models = [m.get("name", "") for m in response.json().get("models", [])]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException as exc:
            return ConnectivityResult(ok=False, detail=f"unreachable ({type(exc).__name__})")


class GeminiAdapter:
    provider_type = "gemini"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None) -> GenerationResult:
        if not api_key:
            raise ProviderError("Gemini API key not configured")
        url = (
            f"{(base_url or 'https://generativelanguage.googleapis.com').rstrip('/')}"
            f"/v1beta/models/{model_key}:generateContent"
        )
        contents: list[dict] = [{"parts": [{"text": prompt}]}]
        body: dict = {"contents": contents}
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        try:
            response = requests.post(
                url, json=body, params={"key": api_key}, timeout=REQUEST_TIMEOUT
            )
            response.raise_for_status()
            data = response.json()
            text_out = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            usage = data.get("usageMetadata", {})
            return GenerationResult(
                text=text_out,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("promptTokenCount"),
                completion_tokens=usage.get("candidatesTokenCount"),
            )
        except requests.RequestException as exc:
            logger.warning("Gemini generation failed: %s", type(exc).__name__)
            raise ProviderError("Gemini request failed") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        url = (
            f"{(base_url or 'https://generativelanguage.googleapis.com').rstrip('/')}"
            f"/v1beta/models"
        )
        try:
            response = requests.get(url, params={"key": api_key}, timeout=10)
            response.raise_for_status()
            models = [m.get("name", "") for m in response.json().get("models", [])]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable or invalid key")


class OpenAIAdapter:
    provider_type = "openai"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None) -> GenerationResult:
        if not api_key:
            raise ProviderError("OpenAI API key not configured")
        url = f"{(base_url or 'https://api.openai.com/v1').rstrip('/')}/chat/completions"
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        try:
            response = requests.post(
                url,
                json={"model": model_key, "messages": messages},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            usage = data.get("usage", {})
            return GenerationResult(
                text=data.get("choices", [{}])[0].get("message", {}).get("content", ""),
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
            )
        except requests.RequestException as exc:
            logger.warning("OpenAI generation failed: %s", type(exc).__name__)
            raise ProviderError("OpenAI request failed") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        try:
            response = requests.get(
                f"{(base_url or 'https://api.openai.com/v1').rstrip('/')}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10,
            )
            response.raise_for_status()
            models = [m.get("id", "") for m in response.json().get("data", [])]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable or invalid key")


class AnthropicAdapter:
    provider_type = "anthropic"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None) -> GenerationResult:
        if not api_key:
            raise ProviderError("Anthropic API key not configured")
        url = f"{(base_url or 'https://api.anthropic.com').rstrip('/')}/v1/messages"
        body: dict = {
            "model": model_key,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_prompt:
            body["system"] = system_prompt
        try:
            response = requests.post(
                url,
                json=body,
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            text_out = "".join(
                block.get("text", "") for block in data.get("content", [])
            )
            usage = data.get("usage", {})
            return GenerationResult(
                text=text_out,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("input_tokens"),
                completion_tokens=usage.get("output_tokens"),
            )
        except requests.RequestException as exc:
            logger.warning("Anthropic generation failed: %s", type(exc).__name__)
            raise ProviderError("Anthropic request failed") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        try:
            response = requests.post(
                f"{(base_url or 'https://api.anthropic.com').rstrip('/')}/v1/messages",
                json={
                    "model": "claude-3-haiku-20240307",
                    "max_tokens": 1,
                    "messages": [{"role": "user", "content": "ping"}],
                },
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                timeout=10,
            )
            # 400 with an invalid-model error still proves the key authenticates;
            # anything in the 401/403 family means the key is wrong.
            if response.status_code in (401, 403):
                return ConnectivityResult(ok=False, detail="invalid API key")
            return ConnectivityResult(ok=True, detail="connected")
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable")


ADAPTERS: dict[str, object] = {
    OllamaAdapter.provider_type: OllamaAdapter(),
    GeminiAdapter.provider_type: GeminiAdapter(),
    OpenAIAdapter.provider_type: OpenAIAdapter(),
    AnthropicAdapter.provider_type: AnthropicAdapter(),
}


def get_adapter(provider_type: str):
    adapter = ADAPTERS.get(provider_type)
    if not adapter:
        raise ProviderError(f"Unknown provider type: {provider_type}")
    return adapter
