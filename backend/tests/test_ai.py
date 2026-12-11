import uuid
from datetime import timedelta

import pytest
import requests
from sqlalchemy.orm import Session

from app.core import utcnow
from app.core.config import settings
from app.core.security import create_opaque_token, hash_password, hash_token
from app.models.auth import AuthSession, Profile, UserCredential
from app.services.ai_provider import (
    PROVIDER_REGISTRY,
    AIRequest,
    AIResponse,
    AIStreamChunk,
    OllamaProvider,
)


def _create_profile(db: Session, role: str) -> Profile:
    profile_id = str(uuid.uuid4())
    profile = Profile(
        id=profile_id,
        email=f"{role}@example.test",
        full_name=f"Test {role}",
        role=role,
        active=True,
    )
    db.add(profile)
    db.add(
        UserCredential(
            id=profile_id,
            email_normalized=profile.email,
            password_hash=hash_password("Test1234!"),
            is_active=True,
            activated_at=utcnow(),
        )
    )
    db.commit()
    return profile


def test_ai_providers_require_super_admin(client, test_db):
    user = _create_profile(test_db, "user")
    token = create_opaque_token()

    test_db.add(
        AuthSession(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=settings.auth_session_ttl_minutes),
        )
    )
    test_db.commit()
    client.cookies.set(settings.auth_cookie_name, token)

    response = client.get("/api/v1/ai/providers")
    assert response.status_code == 403
    stream_response = client.post(
        "/api/v1/ai/generate/stream",
        json={"provider": "ollama", "prompt": "Hello"},
    )
    assert stream_response.status_code == 403


def test_super_admin_can_list_ai_providers(client, test_db):
    admin = _create_profile(test_db, "super_admin")
    token = create_opaque_token()

    test_db.add(
        AuthSession(
            user_id=admin.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=settings.auth_session_ttl_minutes),
        )
    )
    test_db.commit()
    client.cookies.set(settings.auth_cookie_name, token)

    response = client.get("/api/v1/ai/providers")
    assert response.status_code == 200
    assert response.json()["enabled"] is settings.ai_enabled


def test_ai_request_and_response_are_typed():
    request = AIRequest(prompt="Test", model="llama3.1")
    assert request.prompt == "Test"
    assert AIResponse(
        provider="ollama",
        model="llama3.1",
        content="Answer",
        usage={"prompt_tokens": 1, "completion_tokens": 1},
    ).content == "Answer"


def _authenticate_super_admin(client, test_db):
    admin = _create_profile(test_db, "super_admin")
    token = create_opaque_token()
    test_db.add(
        AuthSession(
            user_id=admin.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=settings.auth_session_ttl_minutes),
        )
    )
    test_db.commit()
    client.cookies.set(settings.auth_cookie_name, token)


def test_ai_stream_emits_incremental_deltas_and_completion(
    client, test_db, monkeypatch
):
    _authenticate_super_admin(client, test_db)
    provider = PROVIDER_REGISTRY["ollama"]
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(provider, "available", lambda: True)
    monkeypatch.setattr(
        provider,
        "stream",
        lambda _request: iter(
            [
                AIStreamChunk(text="Hello "),
                AIStreamChunk(
                    text="world",
                    usage={"prompt_tokens": 2, "completion_tokens": 2},
                ),
            ]
        ),
    )

    response = client.post(
        "/api/v1/ai/generate/stream",
        json={"provider": "ollama", "prompt": "Hello"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert 'event: delta\ndata: {"text": "Hello "}' in response.text
    assert 'event: delta\ndata: {"text": "world"}' in response.text
    assert (
        'event: done\ndata: {"provider": "ollama", "model": '
        f'"{settings.ai_default_model}", '
        '"usage": {"prompt_tokens": 2, "completion_tokens": 2}}'
    ) in response.text


def test_ai_stream_reports_actionable_provider_error(client, test_db, monkeypatch):
    _authenticate_super_admin(client, test_db)
    provider = PROVIDER_REGISTRY["ollama"]
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(provider, "available", lambda: True)

    def fail_after_partial_response(_request):
        yield AIStreamChunk(text="Partial")
        raise requests.Timeout()

    monkeypatch.setattr(provider, "stream", fail_after_partial_response)
    response = client.post(
        "/api/v1/ai/generate/stream",
        json={"provider": "ollama", "prompt": "Hello"},
    )

    assert response.status_code == 200
    assert 'event: delta\ndata: {"text": "Partial"}' in response.text
    assert "AI provider timed out" in response.text
    assert "event: done" not in response.text


def test_ollama_stream_closes_upstream_response_when_cancelled(monkeypatch):
    class FakeResponse:
        closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.closed = True

        def raise_for_status(self):
            return None

        def iter_lines(self, decode_unicode=False):
            yield b'{"response":"Partial"}'
            yield b'{"response":"More"}'

    response = FakeResponse()
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: response)
    chunks = iter(OllamaProvider().stream(AIRequest(prompt="Hello")))

    assert next(chunks).text == "Partial"
    chunks.close()
    assert response.closed


def test_sse_provider_stream_adapters_extract_text_and_usage(monkeypatch):
    class FakeResponse:
        def __init__(self, events):
            self.events = events

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def raise_for_status(self):
            return None

        def iter_lines(self, decode_unicode=False):
            yield from self.events

    responses = iter(
        [
            FakeResponse(
                [
                    b'data: {"candidates":[{"content":{"parts":[{"text":"Gemini"}]}}],'
                    b'"usageMetadata":{"promptTokenCount":1,"candidatesTokenCount":2}}',
                    b"",
                ]
            ),
            FakeResponse(
                [
                    b'data: {"choices":[{"delta":{"content":"OpenAI"}}]}',
                    b"",
                    b'data: {"choices":[],"usage":{"prompt_tokens":3,"completion_tokens":4}}',
                    b"",
                    b"data: [DONE]",
                    b"",
                ]
            ),
            FakeResponse(
                [
                    b'data: {"type":"message_start","message":{"usage":{"input_tokens":5}}}',
                    b"",
                    b'data: {"type":"content_block_delta","delta":{"text":"Anthropic"}}',
                    b"",
                    b'data: {"type":"message_delta","usage":{"output_tokens":6}}',
                    b"",
                ]
            ),
        ]
    )
    monkeypatch.setattr(requests, "post", lambda *_args, **_kwargs: next(responses))
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")

    gemini = list(PROVIDER_REGISTRY["gemini"].stream(AIRequest(prompt="Question")))
    openai = list(PROVIDER_REGISTRY["openai"].stream(AIRequest(prompt="Question")))
    anthropic = list(PROVIDER_REGISTRY["anthropic"].stream(AIRequest(prompt="Question")))

    assert "".join(chunk.text for chunk in gemini) == "Gemini"
    assert gemini[-1].usage == {"prompt_tokens": 1, "completion_tokens": 2}
    assert "".join(chunk.text for chunk in openai) == "OpenAI"
    assert openai[-1].usage == {"prompt_tokens": 3, "completion_tokens": 4}
    assert "".join(chunk.text for chunk in anthropic) == "Anthropic"
    assert anthropic[0].usage == {"prompt_tokens": 5}
    assert anthropic[-1].usage == {"completion_tokens": 6}


@pytest.mark.parametrize(
    ("provider_error", "expected_status", "expected_detail"),
    [
        (requests.Timeout(), 504, "timed out"),
        (requests.ConnectionError(), 502, "Cannot reach the AI provider"),
    ],
)
def test_ai_provider_failures_are_actionable(
    client,
    test_db,
    monkeypatch,
    provider_error,
    expected_status,
    expected_detail,
):
    admin = _create_profile(test_db, "super_admin")
    token = create_opaque_token()
    test_db.add(
        AuthSession(
            user_id=admin.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=settings.auth_session_ttl_minutes),
        )
    )
    test_db.commit()
    client.cookies.set(settings.auth_cookie_name, token)

    provider = PROVIDER_REGISTRY["ollama"]
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(provider, "available", lambda: True)

    def fail_generation(_request):
        raise provider_error

    monkeypatch.setattr(provider, "generate", fail_generation)
    response = client.post(
        "/api/v1/ai/generate",
        json={"provider": "ollama", "prompt": "Hello"},
    )

    assert response.status_code == expected_status
    assert expected_detail in response.json()["detail"]
