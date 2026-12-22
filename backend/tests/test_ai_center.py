"""Phase 1 AI Center tests — strict super_admin-only access policy.

Mandatory security tests from the master prompt §18:
non-super-admin rejection, unauthenticated rejection, and basic registry
behaviour. Runs on the same SQLite in-memory fixture as the auth tests.
"""

from __future__ import annotations

import uuid
from unittest.mock import Mock

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import Column, MetaData, String, Table
from sqlalchemy.orm import Session

from app.ai.providers import (
    AnthropicAdapter,
    GeminiAdapter,
    GenerationResult,
    GroqAdapter,
    OllamaAdapter,
    OpenAIAdapter,
    OpenRouterAdapter,
    ProviderError,
)
from app.ai.registry import ProviderRegistryService, decrypt_secret
from app.core import utcnow
from app.core.config import settings
from app.core.security import hash_password
from app.models.auth import Profile, UserCredential


@pytest.fixture()
def _users(test_db: Session):
    def make(email: str, role: str) -> Profile:
        user_id = str(uuid.uuid4())
        profile = Profile(
            id=user_id, email=email, full_name=f"User {email}",
            role=role, active=True,
        )
        credential = UserCredential(
            id=user_id, email_normalized=email, password_hash=hash_password("Test1234!"),
            is_active=True, activated_at=utcnow(),
        )
        credential.profile = profile
        test_db.add_all([profile, credential])
        test_db.commit()
        return profile
    return make


def _login(client: TestClient, email: str) -> bool:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": "Test1234!"}
    )
    return response.status_code == 200


AI_ENDPOINTS = [
    ("GET", "/api/v1/ai/dashboard"),
    ("POST", "/api/v1/ai/bootstrap"),
    ("GET", "/api/v1/ai/providers"),
    ("GET", "/api/v1/ai/models"),
    ("GET", "/api/v1/ai/agents"),
    ("GET", "/api/v1/ai/health"),
]


class TestSuperAdminOnly:
    @pytest.mark.parametrize("method,url", AI_ENDPOINTS)
    def test_unauthenticated_rejected(self, client: TestClient, method: str, url: str):
        response = getattr(client, method.lower())(url)
        assert response.status_code == 401, url

    @pytest.mark.parametrize("method,url", AI_ENDPOINTS)
    def test_non_admin_rejected(self, client: TestClient, test_db: Session,
                                _users, method: str, url: str):
        _users("junior@test.com", "junior_audit")
        assert _login(client, "junior@test.com")
        response = getattr(client, method.lower())(url)
        assert response.status_code == 403, url

    @pytest.mark.parametrize("method,url", AI_ENDPOINTS)
    def test_stagiaire_rejected(self, client: TestClient, test_db: Session,
                                _users, method: str, url: str):
        _users("stagiaire@test.com", "stagiaires")
        assert _login(client, "stagiaire@test.com")
        response = getattr(client, method.lower())(url)
        assert response.status_code == 403, url

    @pytest.mark.parametrize("method,url", AI_ENDPOINTS)
    def test_super_admin_allowed(self, client: TestClient, test_db: Session,
                                 _users, method: str, url: str):
        _users("admin@test.com", "super_admin")
        assert _login(client, "admin@test.com")
        response = getattr(client, method.lower())(url)
        assert response.status_code == 200, url


class TestProviderRegistry:
    def test_environment_bootstrap_is_idempotent_and_encrypts_keys(
        self, test_db: Session, _users, monkeypatch
    ):
        admin = _users("env-admin@test.com", "super_admin")
        monkeypatch.setattr(settings, "ai_openai_api_key", "test-openai-key")
        monkeypatch.setattr(settings, "ai_gemini_api_key", None)
        monkeypatch.setattr(settings, "ai_anthropic_api_key", None)

        registry = ProviderRegistryService(test_db)
        created = registry.bootstrap_from_environment(created_by=admin.id)
        providers = registry.list_providers()

        assert created == ["ChatGPT (OpenAI)", "Ollama"]
        openai = next(provider for provider in providers if provider.provider_type == "openai")
        assert openai.is_active is True
        assert openai.is_default is False
        assert openai.api_key_encrypted != "test-openai-key"
        assert decrypt_secret(openai.api_key_encrypted) == "test-openai-key"
        ollama = next(provider for provider in providers if provider.provider_type == "ollama")
        assert ollama.is_default is True
        assert registry.bootstrap_from_environment(created_by=admin.id) == []

    def test_environment_bootstrap_refreshes_existing_ollama_url_and_key(
        self, test_db: Session, _users, monkeypatch
    ):
        admin = _users("env-refresh@test.com", "super_admin")
        monkeypatch.setattr(settings, "ai_ollama_api_key", "old-proxy-token")
        monkeypatch.setattr(
            settings,
            "ai_ollama_base_url",
            "https://old.example",
        )
        registry = ProviderRegistryService(test_db)
        registry.bootstrap_from_environment(created_by=admin.id)

        monkeypatch.setattr(settings, "ai_ollama_api_key", "new-proxy-token")
        monkeypatch.setattr(
            settings,
            "ai_ollama_base_url",
            "https://ollama.excimaa.ca",
        )
        registry.bootstrap_from_environment(created_by=admin.id)

        ollama = next(
            provider
            for provider in registry.list_providers()
            if provider.provider_type == "ollama"
        )
        assert ollama.base_url == "https://ollama.excimaa.ca"
        assert decrypt_secret(ollama.api_key_encrypted) == "new-proxy-token"

    def test_provider_model_discovery_returns_usable_model_ids(self, monkeypatch):
        response = Mock(status_code=200)
        response.raise_for_status.return_value = None
        requests_seen = []

        def fake_get(url, *args, **kwargs):
            requests_seen.append((url, kwargs))
            if "generativelanguage" in url:
                payload = {
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash-preview-tts",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-2.5-flash-image",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-2.5-pro",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-3.5-flash-lite",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-3.5-transcribe",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                    ]
                }
            elif "anthropic" in url:
                payload = {"data": [{"id": "claude-sonnet-4-5"}]}
            else:
                payload = {
                    "data": [
                        {"id": "gpt-4.1-mini"},
                        {"id": "text-embedding-3-small"},
                    ]
                }
            response.json.return_value = payload
            return response

        monkeypatch.setattr("app.ai.providers.requests.get", fake_get)

        gemini = GeminiAdapter().test_connectivity(base_url=None, api_key="test-key")
        anthropic = AnthropicAdapter().test_connectivity(
            base_url=None, api_key="test-key"
        )
        openai = OpenAIAdapter().test_connectivity(
            base_url=None, api_key="test-key"
        )
        groq = GroqAdapter.test_connectivity(base_url=None, api_key="test-key")
        openrouter = OpenRouterAdapter.test_connectivity(
            base_url=None, api_key="test-key"
        )

        assert gemini.models[0] == "gemini-3.5-flash-lite"
        assert "gemini-2.5-flash-preview-tts" not in gemini.models
        assert "gemini-2.5-flash-image" not in gemini.models
        assert "gemini-3.5-transcribe" not in gemini.models
        assert requests_seen[0][1]["headers"] == {"x-goog-api-key": "test-key"}
        assert "params" not in requests_seen[0][1]
        assert anthropic.models == ["claude-sonnet-4-5"]
        assert openai.models == ["gpt-4.1-mini"]
        assert "groq" not in groq.detail
        assert groq.ok is True
        assert openrouter.ok is True

    def test_gemini_generation_uses_key_header_and_reports_retired_models(
        self, monkeypatch
    ):
        success_response = Mock(status_code=200)
        success_response.raise_for_status.return_value = None
        success_response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "OK"}]}}],
        }
        post = Mock(return_value=success_response)
        monkeypatch.setattr("app.ai.providers.requests.post", post)

        result = GeminiAdapter().generate(
            base_url=None,
            api_key="test-key",
            model_key="gemini-3.5-flash-lite",
            prompt="Reply OK",
            system_prompt=None,
        )

        assert result.text == "OK"
        assert post.call_args.kwargs["headers"] == {"x-goog-api-key": "test-key"}
        assert "key=" not in post.call_args.args[0]
        assert post.call_args.kwargs["json"]["contents"] == [
            {"role": "user", "parts": [{"text": "Reply OK"}]}
        ]

        GeminiAdapter().generate(
            base_url=None,
            api_key="test-key",
            model_key="gemini-3.5-flash-lite",
            prompt="And now?",
            system_prompt="Stay brief.",
            history=[
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Hi"},
            ],
        )
        assert post.call_args.kwargs["json"]["contents"] == [
            {"role": "user", "parts": [{"text": "Hello"}]},
            {"role": "model", "parts": [{"text": "Hi"}]},
            {"role": "user", "parts": [{"text": "And now?"}]},
        ]

        retired_response = Mock(status_code=404)
        retired_error = requests.HTTPError(response=retired_response)
        retired_response.raise_for_status.side_effect = retired_error
        monkeypatch.setattr(
            "app.ai.providers.requests.post", Mock(return_value=retired_response)
        )
        with pytest.raises(ProviderError, match="model is unavailable"):
            GeminiAdapter().generate(
                base_url=None,
                api_key="test-key",
                model_key="gemini-2.5-flash",
                prompt="Reply OK",
                system_prompt=None,
            )

    def test_ollama_adapter_uses_optional_cloud_api_key(self, monkeypatch):
        post_response = Mock(status_code=200)
        post_response.raise_for_status.return_value = None
        post_response.json.return_value = {"response": "ready"}
        get_response = Mock(status_code=200)
        get_response.raise_for_status.return_value = None
        get_response.json.return_value = {"models": [{"name": "llama3.2"}]}
        post = Mock(return_value=post_response)
        get = Mock(return_value=get_response)
        monkeypatch.setattr("app.ai.providers.requests.post", post)
        monkeypatch.setattr("app.ai.providers.requests.get", get)

        result = OllamaAdapter().generate(
            base_url="https://ollama.example",
            api_key="test-ollama-key",
            model_key="llama3.2",
            prompt="hello",
            system_prompt=None,
        )
        connectivity = OllamaAdapter().test_connectivity(
            base_url="https://ollama.example",
            api_key="test-ollama-key",
        )

        assert result.text == "ready"
        assert connectivity.models == ["llama3.2"]
        assert post.call_args.kwargs["headers"]["Authorization"] == (
            "Bearer test-ollama-key"
        )
        assert get.call_args.kwargs["headers"]["Authorization"] == (
            "Bearer test-ollama-key"
        )

    def test_create_provider_invalid_type_rejected(
        self, client: TestClient, test_db: Session, _users
    ):
        _users("admin2@test.com", "super_admin")
        assert _login(client, "admin2@test.com")
        response = client.post("/api/v1/ai/providers", json={
            "name": "bad", "display_name": "Bad", "provider_type": "not-real",
        })
        assert response.status_code == 422

    def test_api_key_never_returned(
        self, client: TestClient, test_db: Session, _users
    ):
        _users("admin3@test.com", "super_admin")
        assert _login(client, "admin3@test.com")
        response = client.post("/api/v1/ai/providers", json={
            "name": "gemini-prod", "display_name": "Gemini Prod",
            "provider_type": "gemini", "api_key": "super-secret-key-123",
        })
        assert response.status_code == 201
        body = response.json()
        assert body.get("api_key_encrypted") is None
        assert "super-secret-key-123" not in response.text

    def test_provider_health_lifecycle(
        self, client: TestClient, test_db: Session, _users
    ):
        _users("admin4@test.com", "super_admin")
        assert _login(client, "admin4@test.com")
        created = client.post("/api/v1/ai/providers", json={
            "name": "ollama-local", "display_name": "Ollama Local",
            "provider_type": "ollama",
            "base_url": "http://127.0.0.1:1",  # unreachable on purpose
        }).json()
        result = client.post(f"/api/v1/ai/providers/{created['id']}/test").json()
        assert result["ok"] is False
        after = client.get("/api/v1/ai/providers").json()
        assert after[0]["health_status"] == "unhealthy"


class TestAgents:
    def test_agents_seeded_on_first_list(
        self, client: TestClient, test_db: Session, _users
    ):
        _users("admin5@test.com", "super_admin")
        assert _login(client, "admin5@test.com")
        agents = client.get("/api/v1/ai/agents").json()
        codes = {a["code"] for a in agents}
        assert {"general", "accounting", "audit", "client"} <= codes
        assert len(agents) >= 18


class TestChatDataContext:
    def test_chat_adds_permission_checked_read_only_context(
        self, client: TestClient, test_db: Session, _users, monkeypatch
    ):
        admin = _users("data-admin@test.com", "super_admin")
        assert _login(client, "data-admin@test.com")
        metadata = MetaData()
        clients = Table(
            "clients",
            metadata,
            Column("id", String, primary_key=True),
            Column("client_code", String),
            Column("name", String),
            Column("status", String),
            Column("email", String),
            Column("tax_number", String),
        )
        metadata.create_all(test_db.get_bind())
        test_db.execute(
            clients.insert(),
            {
                "id": "client-1",
                "client_code": "ACME-001",
                "name": "Acme Test Company",
                "status": "active",
                "email": "private@example.test",
                "tax_number": "PRIVATE-TAX-001",
            },
        )
        test_db.commit()
        provider = ProviderRegistryService(test_db).create_provider(
            name="test-chat",
            display_name="Test Chat",
            provider_type="openai",
            base_url=None,
            api_key=None,
            created_by=admin.id,
        )
        provider.is_active = True
        test_db.commit()
        captured = {}

        def fake_generate(self, **kwargs):
            captured.update(kwargs)
            return GenerationResult(
                text="Acme Test Company is active.",
                model_key="test-model",
                provider="openai",
            )

        monkeypatch.setattr(ProviderRegistryService, "generate", fake_generate)

        response = client.post(
            "/api/v1/ai/chat",
            json={
                "agent_code": "general",
                "prompt": "Tell me about client ACME-001",
                "provider_id": provider.id,
                "model_key": "test-model",
            },
        )

        assert response.status_code == 200
        assert "Acme Test Company" in captured["prompt"]
        assert "PRIVATE-TAX-001" not in captured["prompt"]
        assert "private@example.test" not in captured["prompt"]
        assert "read-only" in captured["system_prompt"]
