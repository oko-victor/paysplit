from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    AuditLog, LedgerAccount, LedgerEntry, LedgerTransaction, SalaryAccount,
    Notification, SplitRuleRecord, SplitRunItem, UserProfile, Wallet,
)
from app.services.split_runs import SplitRunError, create_split_preview
from app.services.split_execution import execute_internal_wallet_allocations


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    session.add(UserProfile(
        id="user-1", email="user@example.test", first_name="Test", last_name="User",
        email_verified=True, kyc_status="approved",
    ))
    session.flush()
    salary = SalaryAccount(
        id="salary-account-1", user_id="user-1", provider="paystack",
        provider_account_id="test-account-1", bank_name="Test Bank",
        account_number="0000000000", account_name="Test User", status="active",
    )
    salary_ledger = LedgerAccount(
        id="salary-ledger", user_id="user-1", account_type="salary_collection",
        reference_id="salary-account-1", currency="NGN",
    )
    clearing = LedgerAccount(
        id="clearing-ledger", user_id="user-1", account_type="provider_clearing",
        reference_id="test-provider", currency="NGN",
    )
    wallet = Wallet(id="wallet-1", user_id="user-1", name="Savings", category="Savings")
    session.add_all([salary, salary_ledger, clearing, wallet])
    session.flush()
    source = LedgerTransaction(
        id="salary-tx-1", user_id="user-1", transaction_type="salary_payin",
        idempotency_key="provider-pay-in-1", status="successful",
    )
    session.add(source)
    session.flush()
    session.add_all([
        LedgerEntry(
            transaction_id=source.id, account_id=clearing.id, direction="debit",
            amount_kobo=10_000, currency="NGN",
        ),
        LedgerEntry(
            transaction_id=source.id, account_id=salary_ledger.id, direction="credit",
            amount_kobo=10_000, currency="NGN",
        ),
        SplitRuleRecord(
            id="rule-1", user_id="user-1", destination_type="wallet",
            destination_id=wallet.id, method="percentage", percentage=Decimal("20.00"),
            fixed_amount_kobo=None, priority=1, is_active=True,
        ),
    ])
    session.commit()
    yield session
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_preview_persists_ordered_allocations_without_moving_money(db):
    plan = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    assert plan.run.salary_amount_kobo == 10_000
    assert plan.run.allocated_kobo == 2_000
    assert plan.run.remaining_kobo == 8_000
    assert plan.run.status == "planned"
    assert len(plan.items) == 1
    assert plan.items[0].requested_kobo == 2_000
    assert db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.transaction_type == "wallet_allocation"
    )) is None
    preview_audit = db.scalar(select(AuditLog).where(
        AuditLog.action == "split_run.previewed",
        AuditLog.entity_id == plan.run.id,
    ))
    assert preview_audit is not None
    assert preview_audit.details["rule_count"] == 1


def test_preview_is_idempotent_for_the_same_salary_transaction(db):
    first = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    second = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    assert first.run.id == second.run.id
    assert len(db.scalars(select(SplitRunItem).where(
        SplitRunItem.split_run_id == first.run.id
    )).all()) == 1


def test_preview_rejects_unconfirmed_salary_transaction(db):
    source = db.get(LedgerTransaction, "salary-tx-1")
    source.status = "pending"
    db.commit()
    with pytest.raises(SplitRunError, match="successful"):
        create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")


def test_preview_rejects_another_users_salary_transaction(db):
    with pytest.raises(SplitRunError, match="successful"):
        create_split_preview(db, user_id="different-user", salary_transaction_id="salary-tx-1")



def test_execute_posts_wallet_allocation_once_and_updates_balance(db):
    plan = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    db.add(LedgerAccount(
        id="wallet-ledger", user_id="user-1", account_type="wallet",
        reference_id="wallet-1", currency="NGN",
    ))
    db.commit()

    executed = execute_internal_wallet_allocations(
        db, user_id="user-1", run_id=plan.run.id
    )
    assert executed.status == "successful"
    assert executed.allocated_kobo == 2_000
    assert executed.remaining_kobo == 8_000

    wallet_balance = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
        LedgerEntry.account_id == "wallet-ledger", LedgerEntry.direction == "credit"
    ))
    assert wallet_balance == 2_000
    allocation_count = db.scalar(select(func.count(LedgerTransaction.id)).where(
        LedgerTransaction.transaction_type == "wallet_allocation"
    ))
    assert allocation_count == 1
    audit_event = db.scalar(select(AuditLog).where(
        AuditLog.action == "split_run.executed",
        AuditLog.entity_id == plan.run.id,
    ))
    assert audit_event is not None
    assert audit_event.details["wallet_allocations"] == 1

    notifications = db.scalars(select(Notification).where(
        Notification.user_id == "user-1",
        Notification.notification_type == "split.completed",
    )).all()
    assert len(notifications) == 1
    assert notifications[0].data["split_run_id"] == plan.run.id
    assert "internal wallets" in notifications[0].message

    repeated = execute_internal_wallet_allocations(
        db, user_id="user-1", run_id=plan.run.id
    )
    assert repeated.id == executed.id
    assert db.scalar(select(func.count(LedgerTransaction.id)).where(
        LedgerTransaction.transaction_type == "wallet_allocation"
    )) == 1
    assert db.scalar(select(func.count(Notification.id)).where(
        Notification.user_id == "user-1",
        Notification.notification_type == "split.completed",
    )) == 1



def test_preview_uses_remaining_salary_funds_but_original_salary_percentage(db):
    spend = LedgerTransaction(
        id="prior-spend", user_id="user-1", transaction_type="manual_withdrawal",
        idempotency_key="prior-spend-key", status="successful",
    )
    db.add(spend)
    db.flush()
    db.add_all([
        LedgerEntry(
            transaction_id=spend.id, account_id="salary-ledger", direction="debit",
            amount_kobo=4_000, currency="NGN",
        ),
        LedgerEntry(
            transaction_id=spend.id, account_id="clearing-ledger", direction="credit",
            amount_kobo=4_000, currency="NGN",
        ),
    ])
    db.commit()

    plan = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    assert plan.run.salary_amount_kobo == 10_000
    assert plan.run.allocated_kobo == 2_000
    assert plan.run.remaining_kobo == 4_000
    assert plan.items[0].requested_kobo == 2_000
    assert plan.items[0].available_kobo == 6_000



def test_execution_fails_when_all_previewed_allocations_are_no_longer_funded(db):
    plan = create_split_preview(db, user_id="user-1", salary_transaction_id="salary-tx-1")
    spend = LedgerTransaction(
        id="late-spend", user_id="user-1", transaction_type="manual_withdrawal",
        idempotency_key="late-spend-key", status="successful",
    )
    db.add(spend)
    db.flush()
    db.add_all([
        LedgerEntry(
            transaction_id=spend.id, account_id="salary-ledger", direction="debit",
            amount_kobo=10_000, currency="NGN",
        ),
        LedgerEntry(
            transaction_id=spend.id, account_id="clearing-ledger", direction="credit",
            amount_kobo=10_000, currency="NGN",
        ),
    ])
    db.commit()

    executed = execute_internal_wallet_allocations(
        db, user_id="user-1", run_id=plan.run.id
    )
    assert executed.status == "failed"
    assert executed.allocated_kobo == 0
    assert plan.items[0].status == "skipped_insufficient_funds"
