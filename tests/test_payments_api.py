import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import current_profile
from app.core.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import ProviderWebhookEvent, SalaryAccount, UserProfile


@pytest.fixture
def payment_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    profile = UserProfile(
        id="payment-user",
        email="payment@example.test",
        first_name="Test",
        last_name="User",
        email_verified=True,
        kyc_status="not_started",
    )
    db.add(profile)
    db.commit()
    db.close()

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    async def override_profile():
        return UserProfile(
            id="payment-user",
            email="payment@example.test",
            first_name="Test",
            last_name="User",
            email_verified=True,
            kyc_status="not_started",
        )

    monkeypatch.setattr(settings, "paystack_secret_key", "sk_test_unit_test_secret")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_profile] = override_profile

    with TestClient(app) as client:
        yield client, TestingSession

    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def signed_headers(body: bytes):
    signature = hmac.new(
        b"sk_test_unit_test_secret", body, hashlib.sha512
    ).hexdigest()
    return {"x-paystack-signature": signature}


def test_salary_account_is_not_fabricated_when_missing(payment_client):
    client, _ = payment_client
    response = client.get("/salary-account")
    assert response.status_code == 200
    assert response.json() == {"status": "not_provisioned", "account": None}


def test_salary_account_number_is_masked(payment_client):
    client, session_factory = payment_client
    db = session_factory()
    db.add(
        SalaryAccount(
            user_id="payment-user",
            provider="paystack",
            provider_account_id="provider-account-1",
            bank_name="Test Bank",
            account_number="1234567890",
            account_name="Test User",
            status="active",
        )
    )
    db.commit()
    db.close()

    response = client.get("/salary-account")
    assert response.status_code == 200
    assert response.json()["account"]["account_number"] == "******7890"


def test_financial_eligibility_reports_missing_kyc_and_salary_account(payment_client):
    client, _ = payment_client
    response = client.get("/eligibility")
    assert response.status_code == 200
    body = response.json()
    assert body["eligible"] is False
    assert "identity_verification_not_approved" in body["blockers"]
    assert "salary_account_not_active" in body["blockers"]


def test_paystack_webhook_requires_valid_signature(payment_client):
    client, _ = payment_client
    body = json.dumps({
        "event": "charge.success",
        "data": {"reference": "salary-ref-001", "amount": 25000000, "currency": "NGN"},
    }).encode()
    response = client.post("/webhooks/paystack", content=body)
    assert response.status_code == 400


def test_paystack_webhook_is_idempotent_and_does_not_post_ledger(payment_client):
    client, session_factory = payment_client
    body = json.dumps({
        "event": "charge.success",
        "data": {"reference": "salary-ref-002", "amount": 25000000, "currency": "NGN"},
    }).encode()
    headers = signed_headers(body)

    first = client.post("/webhooks/paystack", content=body, headers=headers)
    second = client.post("/webhooks/paystack", content=body, headers=headers)

    assert first.status_code == 202
    assert first.json()["duplicate"] is False
    assert first.json()["processing_status"] == "unmatched_reference"
    assert second.status_code == 202
    assert second.json()["duplicate"] is True

    db = session_factory()
    events = db.scalars(select(ProviderWebhookEvent)).all()
    assert len(events) == 1
    assert events[0].external_reference == "salary-ref-002"
    db.close()


def test_payment_intent_reference_is_a_real_id_not_none(payment_client):
    client, session_factory = payment_client
    db = session_factory()
    db.add(SalaryAccount(
        id="sa-1", user_id="payment-user", provider="paystack",
        provider_account_id="pa-1", bank_name="Test Bank",
        account_number="0123456789", account_name="Test User", status="active",
    ))
    db.commit()
    db.close()

    response = client.post("/payment-intents", json={"amount_kobo": 5000000})
    assert response.status_code == 201
    reference = response.json()["reference"]
    assert reference.startswith("PSPLIT-")
    assert "None" not in reference
    # The reference must match the stored intent's id prefix format.
    assert len(reference) > len("PSPLIT-")
