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


def conversation_turns(
    history: list[dict] | None,
    prompt: str,
) -> list[dict[str, str]]:
    """Build a user/assistant transcript that every provider can send."""
    turns: list[dict[str, str]] = []
    for item in history or []:
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] = f"{turns[-1]['content']}\n\n{content}"
        else:
            turns.append({"role": role, "content": content})
    if turns and turns[-1]["role"] == "user":
        turns[-1]["content"] = f"{turns[-1]['content']}\n\n{prompt}"
    else:
        turns.append({"role": "user", "content": prompt})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    return turns


def message_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text") or part.get("content") or ""
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts).strip()
    return ""


def provider_http_error(provider_name: str, exc: requests.HTTPError) -> str:
    response = exc.response
    status_code = response.status_code if response is not None else None
    detail = ""
    if response is not None:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                detail = str(error.get("message") or "")[:300]
            elif isinstance(error, str):
                detail = error[:300]
            elif isinstance(payload.get("message"), str):
                detail = payload["message"][:300]
    if status_code == 404:
        return (
            f"{provider_name} model is unavailable. Refresh the provider models "
            "and select a currently available model."
        )
    if status_code in (401, 403):
        return f"{provider_name} rejected the API key or access."
    if status_code == 429:
        return f"{provider_name} request limit reached. Try again later."
    if status_code == 402:
        return f"{provider_name} has insufficient credits or quota."
    if status_code == 400:
        message = f"{provider_name} rejected the request. Check the selected model."
        return f"{message} {detail}".strip()
    if detail:
        return f"{provider_name} request failed: {detail}"
    return f"{provider_name} request failed. Try again later."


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
                 prompt: str, system_prompt: str | None,
                 history: list[dict] | None = None) -> GenerationResult:
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(conversation_turns(history, prompt))
        try:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            if settings.ollama_access_client_id:
                headers["CF-Access-Client-Id"] = settings.ollama_access_client_id
            if settings.ollama_access_client_secret:
                headers["CF-Access-Client-Secret"] = settings.ollama_access_client_secret
            response = requests.post(
                f"{(base_url or settings.ai_ollama_base_url).rstrip('/')}/api/chat",
                json={"model": model_key, "messages": messages, "stream": False},
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            text = message_text(data.get("message", {}).get("content")) or message_text(
                data.get("response")
            )
            if not text:
                raise ProviderError("Ollama returned an empty reply")
            return GenerationResult(
                text=text,
                model_key=model_key,
                provider=self.provider_type,
            )
        except ProviderError:
            raise
        except requests.HTTPError as exc:
            logger.warning("Ollama generation failed: HTTP error")
            raise ProviderError(provider_http_error("Ollama", exc)) from exc
        except requests.RequestException as exc:
            logger.warning("Ollama generation failed: %s", type(exc).__name__)
            raise ProviderError("Could not reach Ollama. Check that it is running.") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        url = f"{(base_url or settings.ai_ollama_base_url).rstrip('/')}/api/tags"
        try:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            if settings.ollama_access_client_id:
                headers["CF-Access-Client-Id"] = settings.ollama_access_client_id
            if settings.ollama_access_client_secret:
                headers["CF-Access-Client-Secret"] = settings.ollama_access_client_secret
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            models = [m.get("name", "") for m in response.json().get("models", [])]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException as exc:
            return ConnectivityResult(ok=False, detail=f"unreachable ({type(exc).__name__})")


class GeminiAdapter:
    provider_type = "gemini"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None,
                 history: list[dict] | None = None) -> GenerationResult:
        if not api_key:
            raise ProviderError("Gemini API key not configured")
        url = (
            f"{(base_url or 'https://generativelanguage.googleapis.com').rstrip('/')}"
            f"/v1beta/models/{model_key}:generateContent"
        )
        contents = [
            {
                "role": "model" if turn["role"] == "assistant" else "user",
                "parts": [{"text": turn["content"]}],
            }
            for turn in conversation_turns(history, prompt)
        ]
        body: dict = {"contents": contents}
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        try:
            response = requests.post(
                url,
                json=body,
                headers={"x-goog-api-key": api_key},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            parts = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [])
            )
            text_out = message_text(parts)
            if not text_out:
                raise ProviderError("Gemini returned an empty reply")
            usage = data.get("usageMetadata", {})
            return GenerationResult(
                text=text_out,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("promptTokenCount"),
                completion_tokens=usage.get("candidatesTokenCount"),
            )
        except ProviderError:
            raise
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else None
            logger.warning("Gemini generation failed: HTTP %s", status_code)
            raise ProviderError(provider_http_error("Gemini", exc)) from exc
        except requests.RequestException as exc:
            logger.warning("Gemini generation failed: %s", type(exc).__name__)
            raise ProviderError("Could not reach Gemini. Check the network and retry.") from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        url = (
            f"{(base_url or 'https://generativelanguage.googleapis.com').rstrip('/')}"
            f"/v1beta/models"
        )
        try:
            response = requests.get(
                url, headers={"x-goog-api-key": api_key}, timeout=10
            )
            response.raise_for_status()
            models = []
            specialized_model_markers = (
                "-tts",
                "-image",
                "-audio",
                "-live",
                "computer-use",
                "transcribe",
                "lyria",
                "veo",
            )
            for model in response.json().get("models", []):
                name = model.get("name", "").removeprefix("models/")
                methods = model.get("supportedGenerationMethods", [])
                if (
                    (not methods or "generateContent" in methods)
                    and not any(marker in name.lower() for marker in specialized_model_markers)
                ):
                    models.append(name)

            preferred_models = {
                "gemini-3.5-flash-lite": 0,
                "gemini-3.5-flash": 1,
                "gemini-3.6-flash": 2,
            }
            models.sort(key=lambda name: (preferred_models.get(name, 3), name))
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable or invalid key")


class OpenAIAdapter:
    provider_type = "openai"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None,
                 history: list[dict] | None = None) -> GenerationResult:
        if not api_key:
            raise ProviderError("OpenAI API key not configured")
        url = f"{(base_url or 'https://api.openai.com/v1').rstrip('/')}/chat/completions"
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(conversation_turns(history, prompt))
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
            text = message_text(
                data.get("choices", [{}])[0].get("message", {}).get("content")
            )
            if not text:
                raise ProviderError("OpenAI returned an empty reply")
            return GenerationResult(
                text=text,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
            )
        except ProviderError:
            raise
        except requests.HTTPError as exc:
            logger.warning("OpenAI generation failed: HTTP error")
            raise ProviderError(provider_http_error("OpenAI", exc)) from exc
        except requests.RequestException as exc:
            logger.warning("OpenAI generation failed: %s", type(exc).__name__)
            raise ProviderError("Could not reach OpenAI. Check the network and retry.") from exc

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
            models = [
                model.get("id", "")
                for model in response.json().get("data", [])
                if model.get("id", "").startswith(("gpt-", "o1", "o3", "o4", "chatgpt-"))
            ]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable or invalid key")


class AnthropicAdapter:
    provider_type = "anthropic"

    def generate(self, *, base_url: str | None, api_key: str | None, model_key: str,
                 prompt: str, system_prompt: str | None,
                 history: list[dict] | None = None) -> GenerationResult:
        if not api_key:
            raise ProviderError("Anthropic API key not configured")
        url = f"{(base_url or 'https://api.anthropic.com').rstrip('/')}/v1/messages"
        body: dict = {
            "model": model_key,
            "max_tokens": 4096,
            "messages": conversation_turns(history, prompt),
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
            text_out = message_text(data.get("content", []))
            if not text_out:
                raise ProviderError("Anthropic returned an empty reply")
            usage = data.get("usage", {})
            return GenerationResult(
                text=text_out,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("input_tokens"),
                completion_tokens=usage.get("output_tokens"),
            )
        except ProviderError:
            raise
        except requests.HTTPError as exc:
            logger.warning("Anthropic generation failed: HTTP error")
            raise ProviderError(provider_http_error("Anthropic", exc)) from exc
        except requests.RequestException as exc:
            logger.warning("Anthropic generation failed: %s", type(exc).__name__)
            raise ProviderError(
                "Could not reach Anthropic. Check the network and retry."
            ) from exc

    def test_connectivity(self, *, base_url: str | None,
                          api_key: str | None) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        try:
            response = requests.get(
                f"{(base_url or 'https://api.anthropic.com').rstrip('/')}/v1/models",
                params={"limit": 1000},
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                timeout=10,
            )
            if response.status_code in (401, 403):
                return ConnectivityResult(ok=False, detail="invalid API key")
            response.raise_for_status()
            models = [model.get("id", "") for model in response.json().get("data", [])]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable")


class OpenAICompatibleAdapter:
    provider_type = ""
    display_name = ""
    default_base_url = ""

    def __init__(
        self,
        provider_type: str,
        display_name: str,
        default_base_url: str,
    ) -> None:
        self.provider_type = provider_type
        self.display_name = display_name
        self.default_base_url = default_base_url

    def generate(
        self,
        *,
        base_url: str | None,
        api_key: str | None,
        model_key: str,
        prompt: str,
        system_prompt: str | None,
        history: list[dict] | None = None,
    ) -> GenerationResult:
        if not api_key:
            raise ProviderError(f"{self.display_name} API key not configured")
        url = f"{(base_url or self.default_base_url).rstrip('/')}/chat/completions"
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(conversation_turns(history, prompt))
        headers = {"Authorization": f"Bearer {api_key}"}
        if self.provider_type == "openrouter":
            headers.update(
                {
                    "HTTP-Referer": "https://pajes-seven.vercel.app",
                    "X-Title": "PAJES",
                }
            )
        try:
            response = requests.post(
                url,
                json={"model": model_key, "messages": messages},
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            data = response.json()
            usage = data.get("usage", {})
            text = message_text(
                data.get("choices", [{}])[0].get("message", {}).get("content")
            )
            if not text:
                raise ProviderError(f"{self.display_name} returned an empty reply")
            return GenerationResult(
                text=text,
                model_key=model_key,
                provider=self.provider_type,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
            )
        except ProviderError:
            raise
        except requests.HTTPError as exc:
            logger.warning("%s generation failed: HTTP error", self.display_name)
            raise ProviderError(provider_http_error(self.display_name, exc)) from exc
        except requests.RequestException as exc:
            logger.warning("%s generation failed: %s", self.display_name, type(exc).__name__)
            raise ProviderError(
                f"Could not reach {self.display_name}. Check the network and retry."
            ) from exc

    def test_connectivity(
        self,
        *,
        base_url: str | None,
        api_key: str | None,
    ) -> ConnectivityResult:
        if not api_key:
            return ConnectivityResult(ok=False, detail="API key not configured")
        headers = {"Authorization": f"Bearer {api_key}"}
        if self.provider_type == "openrouter":
            headers.update(
                {
                    "HTTP-Referer": "https://pajes-seven.vercel.app",
                    "X-Title": "PAJES",
                }
            )
        try:
            response = requests.get(
                f"{(base_url or self.default_base_url).rstrip('/')}/models",
                headers=headers,
                timeout=10,
            )
            response.raise_for_status()
            data = response.json().get("data", [])
            models = [
                model.get("id", "")
                for model in data
                if isinstance(model, dict) and model.get("id")
            ]
            return ConnectivityResult(ok=True, detail="connected", models=models)
        except requests.RequestException:
            return ConnectivityResult(ok=False, detail="unreachable or invalid key")


GroqAdapter = OpenAICompatibleAdapter(
    "groq",
    "Groq",
    "https://api.groq.com/openai/v1",
)
OpenRouterAdapter = OpenAICompatibleAdapter(
    "openrouter",
    "OpenRouter",
    "https://openrouter.ai/api/v1",
)


ADAPTERS: dict[str, object] = {
    OllamaAdapter.provider_type: OllamaAdapter(),
    GeminiAdapter.provider_type: GeminiAdapter(),
    OpenAIAdapter.provider_type: OpenAIAdapter(),
    AnthropicAdapter.provider_type: AnthropicAdapter(),
    GroqAdapter.provider_type: GroqAdapter,
    OpenRouterAdapter.provider_type: OpenRouterAdapter,
}


def get_adapter(provider_type: str):
    adapter = ADAPTERS.get(provider_type)
    if not adapter:
        raise ProviderError(f"Unknown provider type: {provider_type}")
    return adapter
