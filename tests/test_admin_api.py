import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import AuditLog, Beneficiary, SalaryAccount, UserProfile, Wallet


@pytest.fixture
def admin_client(monkeypatch):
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
    monkeypatch.setattr(settings, "jwt_secret", "test-admin-jwt-secret")
    monkeypatch.setattr(settings, "admin_email", "admin@example.com")
    monkeypatch.setattr(settings, "admin_password", "test-only-admin-password")
    monkeypatch.setattr(settings, "admin_token_minutes", 10)

    db = TestingSession()
    user = UserProfile(
        id="admin-test-user",
        email="customer@example.com",
        first_name="Test",
        last_name="Customer",
        email_verified=True,
        kyc_status="approved",
    )
    db.add(user)
    db.flush()
    db.add_all([
        Wallet(
            id="admin-test-wallet",
            user_id=user.id,
            name="Emergency",
            category="savings",
        ),
        Beneficiary(
            id="admin-test-beneficiary",
            user_id=user.id,
            name="Test Recipient",
            category="family",
            bank_code="001",
            account_number="1234567890",
            account_name="Test Recipient",
        ),
        SalaryAccount(
            id="admin-test-salary",
            user_id=user.id,
            provider="test-provider",
            provider_account_id="test-provider-account",
            bank_name="Test Bank",
            account_number="1234567890",
            account_name="Test Customer",
            status="active",
        ),
    ])
    db.commit()
    db.close()

    with TestClient(app) as client:
        yield client, TestingSession
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _login(client):
    response = client.post(
        "/admin/auth/login",
        json={"email": "admin@example.com", "password": "test-only-admin-password"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_admin_routes_require_separate_admin_token(admin_client):
    client, _ = admin_client
    assert client.get("/admin/dashboard").status_code == 401
    assert client.get("/admin/users", headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_admin_login_rejects_wrong_credentials(admin_client):
    client, _ = admin_client
    response = client.post(
        "/admin/auth/login",
        json={"email": "admin@example.com", "password": "wrong-password"},
    )
    assert response.status_code == 401


def test_admin_can_view_dashboard_and_user_records(admin_client):
    client, _ = admin_client
    headers = _login(client)

    profile = client.get("/admin/me", headers=headers)
    dashboard = client.get("/admin/dashboard", headers=headers)
    users = client.get("/admin/users", headers=headers)

    assert profile.status_code == 200
    assert profile.json() == {"email": "admin@example.com", "role": "admin"}
    assert dashboard.status_code == 200
    assert dashboard.json()["users"] == 1
    assert dashboard.json()["active_salary_accounts"] == 1
    assert users.status_code == 200
    assert users.json()["items"][0]["email"] == "customer@example.com"


def test_admin_views_mask_salary_and_beneficiary_account_numbers(admin_client):
    client, _ = admin_client
    headers = _login(client)

    salary = client.get("/admin/salary-accounts", headers=headers)
    beneficiaries = client.get("/admin/beneficiaries", headers=headers)

    assert salary.status_code == 200
    assert salary.json()["items"][0]["account_number"] == "******7890"
    assert beneficiaries.status_code == 200
    assert beneficiaries.json()["items"][0]["account_number"] == "******7890"
    assert "1234567890" not in salary.text
    assert "1234567890" not in beneficiaries.text


def test_admin_access_is_audited_without_linking_admin_to_customer(admin_client):
    client, session_factory = admin_client
    headers = _login(client)
    response = client.get("/admin/users", headers=headers)
    assert response.status_code == 200

    db = session_factory()
    events = db.scalars(
        select(AuditLog).where(AuditLog.actor_type == "admin")
    ).all()
    assert any(event.action == "admin.login_succeeded" for event in events)
    assert any(event.action == "admin.users_listed" for event in events)
    assert all(event.user_id is None for event in events)
    assert all(event.details.get("admin_email") == "admin@example.com" for event in events)
    db.close()


def test_admin_list_pagination_is_validated(admin_client):
    client, _ = admin_client
    headers = _login(client)
    response = client.get("/admin/users?limit=500", headers=headers)
    assert response.status_code == 422


def test_admin_can_approve_kyc_and_provision_salary_account(admin_client):
    client, session_factory = admin_client
    headers = _login(client)

    db = session_factory()
    db.add(UserProfile(
        id="fresh-user", email="fresh@example.com", first_name="Fresh",
        last_name="User", email_verified=True, kyc_status="not_started",
    ))
    db.commit()
    db.close()

    kyc = client.post(
        "/admin/users/admin-test-user/kyc-approve",
        json={"user_id": "ignored"},
        headers=headers,
    )
    assert kyc.status_code == 200
    assert kyc.json()["kyc_status"] == "approved"

    provision = client.post(
        "/admin/salary-accounts/provision",
        json={
            "user_id": "fresh-user",
            "bank_name": "Test Bank",
            "account_number": "0123456789",
            "account_name": "Test Customer",
        },
        headers=headers,
    )
    assert provision.status_code == 201
    assert provision.json()["status"] == "active"
    assert provision.json()["account_number"].startswith("*")
    assert not provision.json()["account_number"].startswith("0123456789")

    # A second provision is refused: one salary account per user.
    again = client.post(
        "/admin/salary-accounts/provision",
        json={
            "user_id": "admin-test-user",
            "bank_name": "Test Bank",
            "account_number": "0123456789",
            "account_name": "Test Customer",
        },
        headers=headers,
    )
    assert again.status_code == 409


def test_admin_write_actions_require_admin_token(admin_client):
    client, session_factory = admin_client
    assert client.post(
        "/admin/users/admin-test-user/kyc-approve", json={}
    ).status_code == 401
    assert client.post("/admin/salary-accounts/provision", json={}).status_code == 401
