import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    LedgerAccount,
    LedgerEntry,
    LedgerTransaction,
    ProviderWebhookEvent,
    SalaryAccount,
    UserProfile,
)
from app.services.paystack_reconciliation import reconcile_paystack_event


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    session.add(UserProfile(
        id="user-1",
        email="user@example.test",
        first_name="Test",
        last_name="User",
        email_verified=True,
        kyc_status="approved",
    ))
    session.flush()
    session.add_all([
        SalaryAccount(
            id="salary-1",
            user_id="user-1",
            provider="paystack",
            provider_customer_code="CUS_test_1",
            provider_account_id="DVA_test_1",
            bank_name="Test Bank",
            account_number="0123456789",
            account_name="PaySplit Test User",
            status="active",
        ),
        LedgerAccount(
            id="salary-ledger",
            user_id="user-1",
            account_type="salary_collection",
            reference_id="salary-1",
            currency="NGN",
        ),
        LedgerAccount(
            id="clearing-ledger",
            user_id="user-1",
            account_type="provider_clearing",
            reference_id="paystack",
            currency="NGN",
        ),
    ])
    session.flush()
    session.add(ProviderWebhookEvent(
        id="event-1",
        provider="paystack",
        event_key="charge.success:provider-tx-1",
        event_type="charge.success",
        external_reference="salary-ref-1",
        amount_kobo=125000,
        currency="NGN",
        payload_sha256="a" * 64,
        normalized_data={
            "provider_transaction_id": "provider-tx-1",
            "customer_code": "CUS_test_1",
            "authorization_channel": "dedicated_nuban",
        },
        processing_status="awaiting_reconciliation",
    ))
    session.commit()
    yield session
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def verified_transaction(**overrides):
    result = {
        "id": "provider-tx-1",
        "status": "success",
        "domain": "test",
        "reference": "salary-ref-1",
        "currency": "NGN",
        "amount": 125000,
        "customer": {"customer_code": "CUS_test_1"},
        "channel": "dedicated_nuban",
        "authorization": {"receiver_bank_account_number": "0123456789"},
    }
    result.update(overrides)
    return result


def test_verified_salary_payment_posts_one_balanced_ledger_credit(db, monkeypatch):
    import app.services.paystack_reconciliation as reconciliation

    monkeypatch.setattr(
        reconciliation.paystack,
        "verify_transaction",
        lambda reference: verified_transaction(),
    )

    assert reconcile_paystack_event(db, "event-1") is True

    event = db.get(ProviderWebhookEvent, "event-1")
    transaction = db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.external_reference == "salary-ref-1"
    ))
    assert event.processing_status == "reconciled"
    assert transaction is not None
    assert transaction.transaction_type == "salary_payin"
    assert transaction.status == "successful"

    entries = db.scalars(select(LedgerEntry).where(
        LedgerEntry.transaction_id == transaction.id
    )).all()
    assert len(entries) == 2
    assert sum(x.amount_kobo for x in entries if x.direction == "debit") == 125000
    assert sum(x.amount_kobo for x in entries if x.direction == "credit") == 125000


def test_unmatched_verified_amount_is_rejected_without_ledger_credit(db, monkeypatch):
    import app.services.paystack_reconciliation as reconciliation

    monkeypatch.setattr(
        reconciliation.paystack,
        "verify_transaction",
        lambda reference: verified_transaction(amount=125001),
    )

    assert reconcile_paystack_event(db, "event-1") is True

    event = db.get(ProviderWebhookEvent, "event-1")
    assert event.processing_status == "rejected"
    assert db.scalar(select(func.count(LedgerTransaction.id))) == 0


def test_reconciling_the_same_event_again_does_not_duplicate_credit(db, monkeypatch):
    import app.services.paystack_reconciliation as reconciliation

    monkeypatch.setattr(
        reconciliation.paystack,
        "verify_transaction",
        lambda reference: verified_transaction(),
    )

    reconcile_paystack_event(db, "event-1")
    reconcile_paystack_event(db, "event-1")

    assert db.scalar(select(func.count(LedgerTransaction.id))) == 1
    assert db.scalar(select(func.count(LedgerEntry.id))) == 2


def test_unknown_customer_mapping_is_retried_without_ledger_credit(db, monkeypatch):
    import app.services.paystack_reconciliation as reconciliation

    event = db.get(ProviderWebhookEvent, "event-1")
    event.normalized_data = {
        **event.normalized_data,
        "customer_code": "CUS_unknown",
    }
    db.commit()
    monkeypatch.setattr(
        reconciliation.paystack,
        "verify_transaction",
        lambda reference: verified_transaction(
            customer={"customer_code": "CUS_unknown"}
        ),
    )

    assert reconcile_paystack_event(db, "event-1") is False
    event = db.get(ProviderWebhookEvent, "event-1")
    assert event.processing_status == "awaiting_account_mapping"
    assert db.scalar(select(func.count(LedgerTransaction.id))) == 0
