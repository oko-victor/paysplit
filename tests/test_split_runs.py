from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    LedgerAccount, LedgerEntry, LedgerTransaction, SalaryAccount,
    SplitRuleRecord, SplitRunItem, UserProfile, Wallet,
)
from app.services.split_runs import SplitRunError, create_split_preview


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
