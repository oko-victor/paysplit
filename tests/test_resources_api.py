import os

os.environ.setdefault("JWT_SECRET", "test-secret-that-is-long-enough-for-ci")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import current_profile
from app.db import Base, get_db
from app.main import app
from app.models import UserProfile


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)

    db = TestingSession()
    profile = UserProfile(
        id="test-user-1",
        email="one@example.test",
        first_name="Test",
        last_name="User",
        email_verified=True,
        kyc_status="not_started",
    )
    other_profile = UserProfile(
        id="test-user-2",
        email="two@example.test",
        first_name="Other",
        last_name="User",
        email_verified=True,
        kyc_status="not_started",
    )
    db.add_all([profile, other_profile])
    db.commit()
    db.close()

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    async def override_profile():
        session = TestingSession()
        try:
            yield session.get(UserProfile, "test-user-1")
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_profile] = override_profile

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_wallet_create_and_list(client):
    created = client.post("/wallets", json={"name": "Rent", "category": "Bills"})
    assert created.status_code == 201
    wallet = created.json()
    assert wallet["name"] == "Rent"
    listed = client.get("/wallets")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1


def test_wallet_cannot_be_accessed_by_another_user(client):
    created = client.post("/wallets", json={"name": "Rent", "category": "Bills"}).json()

    async def other_profile():
        return UserProfile(
            id="test-user-2",
            email="two@example.test",
            first_name="Other",
            last_name="User",
            email_verified=True,
            kyc_status="not_started",
        )

    app.dependency_overrides[current_profile] = other_profile
    response = client.patch(f"/wallets/{created['id']}", json={"name": "Changed"})
    assert response.status_code == 404


def test_beneficiary_create_and_list(client):
    created = client.post(
        "/beneficiaries",
        json={
            "name": "Landlord",
            "category": "Housing",
            "bank_code": "000001",
            "account_number": "0123456789",
        },
    )
    assert created.status_code == 201
    beneficiary = client.get("/beneficiaries").json()["items"][0]
    assert beneficiary["name"] == "Landlord"
    assert beneficiary["account_number"] == "******6789"


def test_split_rule_requires_owned_destination(client):
    response = client.post(
        "/split-rules",
        json={
            "destination_type": "wallet",
            "destination_id": "missing-wallet",
            "method": "fixed",
            "fixed_amount_kobo": 500000,
            "priority": 1,
        },
    )
    assert response.status_code == 404


def test_split_rule_create_and_priority_order(client):
    wallet = client.post("/wallets", json={"name": "Savings", "category": "Savings"}).json()
    created = client.post(
        "/split-rules",
        json={
            "destination_type": "wallet",
            "destination_id": wallet["id"],
            "method": "percentage",
            "percentage": "20.00",
            "priority": 2,
        },
    )
    assert created.status_code == 201
    assert client.get("/split-rules").json()["items"][0]["priority"] == 2


def test_only_one_rule_per_destination(client):
    wallet = client.post("/wallets", json={"name": "Savings", "category": "Savings"}).json()
    payload = {
        "destination_type": "wallet",
        "destination_id": wallet["id"],
        "method": "fixed",
        "fixed_amount_kobo": 500000,
        "priority": 1,
    }
    assert client.post("/split-rules", json=payload).status_code == 201
    assert client.post("/split-rules", json=payload).status_code == 409


def test_profile_expected_salary_day_can_be_updated(client):
    response = client.patch("/profile", json={"expected_salary_day": 31})
    assert response.status_code == 200
    assert response.json()["expected_salary_day"] == 31


def test_profile_rejects_invalid_expected_salary_day(client):
    response = client.patch("/profile", json={"expected_salary_day": 32})
    assert response.status_code == 422


def test_new_wallet_starts_with_zero_ledger_balance(client):
    wallet = client.post("/wallets", json={"name": "Emergency", "category": "Savings"}).json()
    response = client.get(f"/wallets/{wallet['id']}/balance")
    assert response.status_code == 200
    assert response.json() == {
        "wallet_id": wallet["id"],
        "balance_kobo": 0,
        "currency": "NGN",
    }


def test_wallet_balance_is_not_visible_to_another_user(client):
    wallet = client.post("/wallets", json={"name": "Emergency", "category": "Savings"}).json()

    async def other_profile():
        return UserProfile(
            id="test-user-2",
            email="two@example.test",
            first_name="Other",
            last_name="User",
            email_verified=True,
            kyc_status="not_started",
        )

    app.dependency_overrides[current_profile] = other_profile
    response = client.get(f"/wallets/{wallet['id']}/balance")
    assert response.status_code == 404



def test_transaction_history_returns_empty_for_new_user(client):
    response = client.get("/transactions")
    assert response.status_code == 200
    assert response.json() == {"items": [], "limit": 50, "offset": 0}


def test_transaction_history_validates_pagination(client):
    assert client.get("/transactions?limit=101").status_code == 422
    assert client.get("/transactions?offset=-1").status_code == 422


def test_wallet_changes_are_recorded_in_audit_log(client):
    created = client.post("/wallets", json={"name": "Reserve", "category": "Savings"})
    assert created.status_code == 201

    response = client.get("/audit-logs")
    assert response.status_code == 200
    events = response.json()["items"]
    assert any(
        event["action"] == "wallet.created"
        and event["entity_id"] == created.json()["id"]
        for event in events
    )


def test_audit_log_validates_pagination(client):
    assert client.get("/audit-logs?limit=101").status_code == 422
    assert client.get("/audit-logs?offset=-1").status_code == 422


def test_deletions_write_only_their_own_audit_events(client):
    wallet = client.post("/wallets", json={"name": "Reserve", "category": "Savings"}).json()
    beneficiary = client.post(
        "/beneficiaries",
        json={
            "name": "Rent",
            "category": "Housing",
            "bank_code": "000001",
            "account_number": "0123456789",
        },
    ).json()
    rule = client.post(
        "/split-rules",
        json={
            "destination_type": "wallet",
            "destination_id": wallet["id"],
            "method": "fixed",
            "fixed_amount_kobo": 100000,
            "priority": 1,
        },
    ).json()

    assert client.delete(f"/split-rules/{rule['id']}").status_code == 204
    assert client.delete(f"/wallets/{wallet['id']}").status_code == 204
    assert client.delete(f"/beneficiaries/{beneficiary['id']}").status_code == 204

    actions = [event["action"] for event in client.get("/audit-logs").json()["items"]]
    assert "split_rule.deleted" in actions
    assert "wallet.deleted" in actions
    assert "beneficiary.deleted" in actions
    assert actions.count("beneficiary.deleted") == 1
    assert actions.count("split_rule.deleted") == 1


def test_wallet_activity_returns_empty_for_new_wallet(client):
    wallet = client.post("/wallets", json={"name": "Emergency", "category": "Savings"}).json()
    response = client.get(f"/wallets/{wallet['id']}/activity")
    assert response.status_code == 200
    assert response.json() == {"items": [], "limit": 50, "offset": 0}


def test_wallet_activity_is_owner_scoped_and_validates_pagination(client):
    wallet = client.post("/wallets", json={"name": "Emergency", "category": "Savings"}).json()
    assert client.get(f"/wallets/{wallet['id']}/activity?limit=101").status_code == 422

    async def other_profile():
        return UserProfile(
            id="test-user-2",
            email="two@example.test",
            first_name="Other",
            last_name="User",
            email_verified=True,
            kyc_status="not_started",
        )

    app.dependency_overrides[current_profile] = other_profile
    response = client.get(f"/wallets/{wallet['id']}/activity")
    assert response.status_code == 404
