import os

os.environ.setdefault("JWT_SECRET", "test-secret-that-is-long-enough-for-ci")

import pytest
from types import SimpleNamespace
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import current_profile
from app.db import Base, get_db
from app.main import app
from app.models import LedgerAccount, UserProfile
from app.services.ledger import EntryInput, post_ledger_transaction


@pytest.fixture
def receipt_client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    db.add_all([
        UserProfile(
            id="receipt-user",
            email="receipt@example.test",
            first_name="Receipt",
            last_name="User",
            email_verified=True,
            kyc_status="approved",
        ),
        UserProfile(
            id="other-user",
            email="other@example.test",
            first_name="Other",
            last_name="User",
            email_verified=True,
            kyc_status="approved",
        ),
        LedgerAccount(
            id="receipt-salary",
            user_id="receipt-user",
            account_type="salary",
            reference_id="salary-account",
            currency="NGN",
        ),
        LedgerAccount(
            id="receipt-wallet",
            user_id="receipt-user",
            account_type="wallet",
            reference_id="wallet-1",
            currency="NGN",
        ),
        LedgerAccount(
            id="other-wallet",
            user_id="other-user",
            account_type="wallet",
            reference_id="wallet-2",
            currency="NGN",
        ),
    ])
    db.commit()
    transaction = post_ledger_transaction(
        db,
        user_id="receipt-user",
        transaction_type="wallet_allocation",
        idempotency_key="receipt-test-allocation",
        entries=[
            EntryInput("receipt-salary", "debit", 125000),
            EntryInput("receipt-wallet", "credit", 125000),
        ],
    )
    transaction_id = transaction.id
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
            yield session.get(UserProfile, "receipt-user")
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_profile] = override_profile

    with TestClient(app) as client:
        yield client, transaction_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_receipt_returns_ledger_backed_transaction(receipt_client):
    client, transaction_id = receipt_client
    response = client.get(f"/transactions/{transaction_id}/receipt")
    assert response.status_code == 200
    body = response.json()
    assert body["transaction_id"] == transaction_id
    assert body["type"] == "wallet_allocation"
    assert body["status"] == "successful"
    assert body["amount_kobo"] == 125000
    assert body["currency"] == "NGN"
    assert len(body["entries"]) == 2


def test_receipt_does_not_expose_another_users_transaction(receipt_client):
    client, transaction_id = receipt_client

    async def other_profile():
        return SimpleNamespace(id="other-user")

    app.dependency_overrides[current_profile] = other_profile
    response = client.get(f"/transactions/{transaction_id}/receipt")
    assert response.status_code == 404


def test_csv_statement_contains_ledger_entries(receipt_client):
    client, transaction_id = receipt_client
    response = client.get("/statements.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert 'filename="paysplit-statement.csv"' in response.headers["content-disposition"]
    assert transaction_id in response.text
    assert "wallet_allocation" in response.text
    assert "125000" in response.text


def test_csv_statement_validates_pagination(receipt_client):
    client, _transaction_id = receipt_client
    assert client.get("/statements.csv?limit=501").status_code == 422
    assert client.get("/statements.csv?offset=-1").status_code == 422



def test_pdf_statement_contains_pdf_and_user_ledger_data(receipt_client):
    client, transaction_id = receipt_client
    response = client.get("/statements.pdf")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert 'filename="paysplit-statement.pdf"' in response.headers["content-disposition"]
    assert response.content.startswith(b"%PDF")
    assert transaction_id.encode() in response.content


def test_pdf_statement_validates_pagination(receipt_client):
    client, _transaction_id = receipt_client
    assert client.get("/statements.pdf?limit=501").status_code == 422
    assert client.get("/statements.pdf?offset=-1").status_code == 422
