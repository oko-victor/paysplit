import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import auth as auth_api
from app.db import Base, get_db
from app.main import app
from app.models import AuditLog, UserProfile


@pytest.fixture
def auth_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as client:
        yield client, TestingSession, monkeypatch
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_registration_creates_profile_and_audit_event_without_secrets(auth_client):
    client, session_factory, monkeypatch = auth_client

    async def fake_sign_up(email, password, first_name, last_name):
        return {"user": {"id": "auth-user-1", "email": email}}

    monkeypatch.setattr(auth_api.supabase_auth, "sign_up", fake_sign_up)
    response = client.post(
        "/auth/register",
        json={
            "first_name": "Test",
            "last_name": "User",
            "email": "auth@example.test",
            "password": "not-a-real-password",
        },
    )
    assert response.status_code == 202
    assert response.json()["user_id"] == "auth-user-1"

    db = session_factory()
    profile = db.get(UserProfile, "auth-user-1")
    event = db.scalar(select(AuditLog).where(AuditLog.action == "auth.registered"))
    assert profile.email == "auth@example.test"
    assert event.user_id == "auth-user-1"
    assert event.details == {}
    assert "auth@example.test" not in str(event.details)
    db.close()


def test_successful_login_is_audited_without_tokens_or_email(auth_client):
    client, session_factory, monkeypatch = auth_client

    async def fake_sign_in(email, password):
        return {
            "access_token": "sensitive-access-token",
            "refresh_token": "sensitive-refresh-token",
            "user": {
                "id": "auth-user-2",
                "email": email,
                "email_confirmed_at": "2026-01-01T00:00:00Z",
            },
        }

    monkeypatch.setattr(auth_api.supabase_auth, "sign_in", fake_sign_in)
    response = client.post(
        "/auth/login",
        json={"email": "login@example.test", "password": "not-a-real-password"},
    )
    assert response.status_code == 200

    db = session_factory()
    event = db.scalar(select(AuditLog).where(AuditLog.action == "auth.login_succeeded"))
    assert event.user_id == "auth-user-2"
    assert event.details == {}
    assert "sensitive-access-token" not in str(event.details)
    assert "login@example.test" not in str(event.details)
    db.close()


def test_password_reset_audit_does_not_store_submitted_email(auth_client):
    client, session_factory, monkeypatch = auth_client

    async def fake_password_reset(email):
        return None

    monkeypatch.setattr(
        auth_api.supabase_auth, "request_password_reset", fake_password_reset
    )
    response = client.post(
        "/auth/password-reset", json={"email": "private@example.test"}
    )
    assert response.status_code == 202

    db = session_factory()
    event = db.scalar(
        select(AuditLog).where(AuditLog.action == "auth.password_reset_requested")
    )
    assert event.user_id is None
    assert event.actor_type == "anonymous"
    assert event.details == {}
    assert "private@example.test" not in str(event.details)
    db.close()
