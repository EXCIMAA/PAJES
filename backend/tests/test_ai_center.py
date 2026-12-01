"""Phase 1 AI Center tests — strict super_admin-only access policy.

Mandatory security tests from the master prompt §18:
non-super-admin rejection, unauthenticated rejection, and basic registry
behaviour. Runs on the same SQLite in-memory fixture as the auth tests.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import utcnow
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
        assert body["api_key_encrypted"] is None or "api_key_encrypted" not in body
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
