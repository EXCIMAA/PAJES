import uuid
from datetime import timedelta

import pytest
import requests
from sqlalchemy.orm import Session

from app.core import utcnow
from app.core.config import settings
from app.core.security import create_opaque_token, hash_password, hash_token
from app.models.auth import AuthSession, Profile, UserCredential
from app.services.ai_provider import PROVIDER_REGISTRY, AIRequest, AIResponse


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
