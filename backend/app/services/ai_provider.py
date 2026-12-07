from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import requests

from app.core.config import settings


@dataclass(frozen=True)
class AIRequest:
    prompt: str
    model: str | None = None
    temperature: float = 0.2
    max_output_tokens: int | None = None
    system_prompt: str | None = None


@dataclass(frozen=True)
class AIResponse:
    provider: str
    model: str
    content: str
    usage: dict[str, int]


class AIProvider(ABC):
    provider_id: str

    @abstractmethod
    def generate(self, request: AIRequest) -> AIResponse:
        raise NotImplementedError

    @abstractmethod
    def available(self) -> bool:
        raise NotImplementedError


class OllamaProvider(AIProvider):
    provider_id = "ollama"

    def available(self) -> bool:
        if not settings.ai_enabled:
            return False
        try:
            response = requests.get(
                f"{settings.ollama_base_url.rstrip('/')}/api/tags",
                timeout=min(settings.ai_request_timeout_seconds, 5),
            )
            return response.ok
        except requests.RequestException:
            return False

    def generate(self, request: AIRequest) -> AIResponse:
        model = request.model or settings.ai_default_model
        payload: dict[str, Any] = {
            "model": model,
            "prompt": request.prompt,
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_output_tokens or settings.ai_max_output_tokens,
            },
        }
        if request.system_prompt:
            payload["system"] = request.system_prompt
        response = requests.post(
            f"{settings.ollama_base_url.rstrip('/')}/api/generate",
            json=payload,
            timeout=settings.ai_request_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        return AIResponse(
            provider=self.provider_id,
            model=str(data.get("model") or model),
            content=str(data.get("response") or ""),
            usage={
                "prompt_tokens": int(data.get("prompt_eval_count") or 0),
                "completion_tokens": int(data.get("eval_count") or 0),
            },
        )


class GeminiProvider(AIProvider):
    provider_id = "gemini"

    def available(self) -> bool:
        return settings.ai_enabled and bool(settings.gemini_api_key)

    def generate(self, request: AIRequest) -> AIResponse:
        if not settings.gemini_api_key:
            raise RuntimeError("Gemini API key is not configured")
        model = request.model or "gemini-2.0-flash"
        url = (
            f"{settings.gemini_base_url.rstrip('/')}/v1beta/models/"
            f"{model}:generateContent"
        )
        contents = [{"role": "user", "parts": [{"text": request.prompt}]}]
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": request.temperature,
                "maxOutputTokens": request.max_output_tokens or settings.ai_max_output_tokens,
            },
        }
        if request.system_prompt:
            payload["systemInstruction"] = {
                "parts": [{"text": request.system_prompt}]
            }
        response = requests.post(
            url,
            params={"key": settings.gemini_api_key},
            json=payload,
            timeout=settings.ai_request_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        content = "".join(str(part.get("text", "")) for part in parts)
        usage = data.get("usageMetadata", {})
        return AIResponse(
            provider=self.provider_id,
            model=model,
            content=content,
            usage={
                "prompt_tokens": int(usage.get("promptTokenCount") or 0),
                "completion_tokens": int(usage.get("candidatesTokenCount") or 0),
            },
        )


class OpenAIProvider(AIProvider):
    provider_id = "openai"

    def available(self) -> bool:
        return settings.ai_enabled and bool(settings.openai_api_key)

    def generate(self, request: AIRequest) -> AIResponse:
        if not settings.openai_api_key:
            raise RuntimeError("OpenAI API key is not configured")
        model = request.model or "gpt-4o-mini"
        messages: list[dict[str, str]] = []
        if request.system_prompt:
            messages.append({"role": "system", "content": request.system_prompt})
        messages.append({"role": "user", "content": request.prompt})
        response = requests.post(
            f"{settings.openai_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={
                "model": model,
                "messages": messages,
                "temperature": request.temperature,
                "max_tokens": request.max_output_tokens or settings.ai_max_output_tokens,
            },
            timeout=settings.ai_request_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        usage = data.get("usage", {})
        return AIResponse(
            provider=self.provider_id,
            model=str(data.get("model") or model),
            content=str(data["choices"][0]["message"]["content"]),
            usage={
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
            },
        )


class AnthropicProvider(AIProvider):
    provider_id = "anthropic"

    def available(self) -> bool:
        return settings.ai_enabled and bool(settings.anthropic_api_key)

    def generate(self, request: AIRequest) -> AIResponse:
        if not settings.anthropic_api_key:
            raise RuntimeError("Anthropic API key is not configured")
        model = request.model or "claude-3-5-haiku-latest"
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_output_tokens or settings.ai_max_output_tokens,
            "messages": [{"role": "user", "content": request.prompt}],
            "temperature": request.temperature,
        }
        if request.system_prompt:
            payload["system"] = request.system_prompt
        response = requests.post(
            f"{settings.anthropic_base_url.rstrip('/')}/messages",
            headers={
                "x-api-key": settings.anthropic_api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=payload,
            timeout=settings.ai_request_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        content = "".join(
            str(block.get("text", ""))
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        usage = data.get("usage", {})
        return AIResponse(
            provider=self.provider_id,
            model=str(data.get("model") or model),
            content=content,
            usage={
                "prompt_tokens": int(usage.get("input_tokens") or 0),
                "completion_tokens": int(usage.get("output_tokens") or 0),
            },
        )


PROVIDER_REGISTRY: dict[str, AIProvider] = {
    provider.provider_id: provider
    for provider in (
        OllamaProvider(),
        GeminiProvider(),
        OpenAIProvider(),
        AnthropicProvider(),
    )
}
