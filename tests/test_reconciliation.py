"""Tests for payment intents, webhook reconciliation and the automatic split."""
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    LedgerAccount, LedgerEntry, LedgerTransaction, Notification, PaymentIntent,
    ProviderWebhookEvent, SalaryAccount, SplitRuleRecord, SplitRun, UserProfile, Wallet,
)
from app.services.reconciliation import (
    reconcile_event, reconcile_pending_events,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    session.add(UserProfile(
        id="user-1", email="user@example.test", first_name="Test", last_name="User",
        email_verified=True, kyc_status="approved", auto_split_enabled=True,
    ))
    session.flush()
    session.add_all([
        SalaryAccount(
            id="salary-account-1", user_id="user-1", provider="paystack",
            provider_account_id="test-account-1", bank_name="Test Bank",
            account_number="0000000000", account_name="Test User", status="active",
        ),
        LedgerAccount(
            id="salary-ledger", user_id="user-1", account_type="salary_collection",
            reference_id="salary-account-1", currency="NGN",
        ),
        LedgerAccount(
            id="clearing-ledger", user_id="user-1", account_type="provider_clearing",
            reference_id="paystack", currency="NGN",
        ),
        Wallet(id="wallet-1", user_id="user-1", name="Savings", category="Savings"),
        SplitRuleRecord(
            id="rule-1", user_id="user-1", destination_type="wallet",
            destination_id="wallet-1", method="percentage", percentage=20,
            fixed_amount_kobo=None, priority=1, is_active=True,
        ),
        PaymentIntent(
            id="intent-1", user_id="user-1", reference="PSPLIT-intent-1",
            amount_kobo=10_000, currency="NGN", status="pending",
        ),
        ProviderWebhookEvent(
            id="event-1", provider="paystack", event_key="charge.success:1",
            event_type="charge.success", external_reference="PSPLIT-intent-1",
            amount_kobo=10_000, currency="NGN", payload_sha256="a" * 64,
            processing_status="awaiting_reconciliation",
        ),
    ])
    session.commit()
    yield session
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _event(db):
    return db.get(ProviderWebhookEvent, "event-1")


def test_reconciliation_posts_salary_credit_and_marks_event(db):
    reconcile_event(db, _event(db))
    assert _event(db).processing_status == "reconciled_salary_credit"

    transaction = db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "salary_payin"
    ))
    assert transaction is not None
    assert transaction.external_reference == "PSPLIT-intent-1"

    intent = db.get(PaymentIntent, "intent-1")
    assert intent.status == "confirmed"
    assert intent.confirmed_at is not None


def test_reconciliation_triggers_the_split_automatically(db):
    reconcile_event(db, _event(db))

    run = db.scalar(select(SplitRun).where(SplitRun.user_id == "user-1"))
    assert run is not None
    assert run.status == "successful"
    assert run.allocated_kobo == 2_000

    allocation = db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "wallet_allocation"
    ))
    assert allocation is not None

    wallet_ledger = db.scalar(select(LedgerAccount).where(
        LedgerAccount.account_type == "wallet", LedgerAccount.reference_id == "wallet-1"
    ))
    entries = db.scalars(select(LedgerEntry).where(
        LedgerEntry.account_id == wallet_ledger.id
    )).all()
    assert sum(e.amount_kobo if e.direction == "credit" else -e.amount_kobo for e in entries) == 2_000

    notification = db.scalar(select(Notification).where(Notification.user_id == "user-1"))
    assert notification is not None
    assert notification.notification_type == "split.completed"


def test_reconciliation_is_idempotent_and_cannot_double_credit(db):
    first = reconcile_event(db, _event(db))
    first_tx_id = db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "salary_payin"
    )).id

    second = reconcile_event(db, first)
    assert second.processing_status == "reconciled_salary_credit"
    assert db.scalar(select(LedgerTransaction.id).where(
        LedgerTransaction.id == first_tx_id
    )) == first_tx_id
    salary_credits = db.scalars(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "salary_payin"
    )).all()
    assert len(salary_credits) == 1


def test_unmatched_reference_is_marked_not_credited(db):
    event = _event(db)
    event.external_reference = "unknown-ref"
    db.commit()
    reconcile_event(db, event)
    assert event.processing_status == "unmatched_reference"
    assert db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "salary_payin"
    )) is None


def test_amount_mismatch_is_marked_not_credited(db):
    event = _event(db)
    event.amount_kobo = 5_000
    db.commit()
    reconcile_event(db, event)
    assert event.processing_status == "amount_mismatch"
    assert db.get(PaymentIntent, "intent-1").status == "pending"


def test_auto_split_disabled_leaves_credit_without_run(db):
    profile = db.get(UserProfile, "user-1")
    profile.auto_split_enabled = False
    db.commit()
    reconcile_event(db, _event(db))
    assert _event(db).processing_status == "reconciled_salary_credit"
    assert db.scalar(select(SplitRun).where(SplitRun.user_id == "user-1")) is None


def test_scheduler_pass_reconciles_pending_events(db):
    reconciled = reconcile_pending_events(db)
    assert [event.id for event in reconciled] == ["event-1"]
    # A second pass finds nothing left to do.
    assert reconcile_pending_events(db) == []
