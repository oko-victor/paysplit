import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import (
    LedgerAccount,
    LedgerEntry,
    Beneficiary,
    BeneficiaryPayout,
    LedgerTransaction,
    ProviderWebhookEvent,
    SalaryAccount,
    SplitRun,
    SplitRunItem,
    UserProfile,
)
from app.services.ledger import EntryInput, post_ledger_transaction
from app.services.paystack_payouts import process_beneficiary_payout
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



def test_verified_payout_and_later_reversal_are_both_ledgered(db, monkeypatch):
    import app.services.paystack_payouts as payouts

    db.add_all([
        LedgerAccount(
            id="holding-1",
            user_id="user-1",
            account_type="beneficiary_payout_holding",
            reference_id="item-1",
            currency="NGN",
        ),
        Beneficiary(
            id="beneficiary-1",
            user_id="user-1",
            name="Test Beneficiary",
            category="family",
            bank_code="000",
            account_number="0123456789",
            account_name="Test Beneficiary",
        ),
        LedgerTransaction(
            id="salary-source",
            user_id="user-1",
            transaction_type="salary_payin",
            idempotency_key="salary-source-key",
            status="successful",
        ),
        SplitRun(
            id="run-1",
            user_id="user-1",
            salary_transaction_id="salary-source",
            idempotency_key="run-key",
            salary_amount_kobo=10000,
            allocated_kobo=10000,
            remaining_kobo=0,
            status="pending_external_transfer",
        ),
    ])
    db.flush()
    db.add_all([
        LedgerEntry(
            transaction_id="salary-source",
            account_id="clearing-ledger",
            direction="debit",
            amount_kobo=10000,
            currency="NGN",
        ),
        LedgerEntry(
            transaction_id="salary-source",
            account_id="salary-ledger",
            direction="credit",
            amount_kobo=10000,
            currency="NGN",
        ),
    ])
    db.add_all([
        SplitRunItem(
            id="item-1",
            split_run_id="run-1",
            rule_id="rule-1",
            destination_type="beneficiary",
            destination_id="beneficiary-1",
            priority=1,
            requested_kobo=10000,
            available_kobo=10000,
            status="payout_initiated",
        ),
        BeneficiaryPayout(
            id="payout-1",
            user_id="user-1",
            split_run_item_id="item-1",
            beneficiary_id="beneficiary-1",
            amount_kobo=10000,
            provider_reference="paysplit-item-1",
            provider_recipient_code="RCP_test_1",
            status="transfer_initiated",
        ),
    ])
    db.flush()
    post_ledger_transaction(
        db,
        user_id="user-1",
        transaction_type="beneficiary_payout_reserved",
        idempotency_key="reserve-payout-1",
        external_reference="paysplit-item-1:reserve",
        entries=[
            EntryInput("salary-ledger", "debit", 10000),
            EntryInput("holding-1", "credit", 10000),
        ],
    )

    transfer = {
        "domain": "test",
        "reference": "paysplit-item-1",
        "currency": "NGN",
        "amount": 10000,
        "recipient": "RCP_test_1",
        "status": "success",
    }
    monkeypatch.setattr(payouts.paystack, "verify_transfer", lambda reference: dict(transfer))

    assert process_beneficiary_payout(db, "payout-1", force_verify=True) == "successful"
    assert db.get(BeneficiaryPayout, "payout-1").status == "successful"

    transfer["status"] = "reversed"
    assert process_beneficiary_payout(db, "payout-1", force_verify=True) == "reversed"

    payout = db.get(BeneficiaryPayout, "payout-1")
    item = db.get(SplitRunItem, "item-1")
    assert payout.status == "reversed"
    assert item.status == "payout_reversed"

    salary_balance = db.scalar(
        select(func.coalesce(func.sum(
            LedgerEntry.amount_kobo * 1
        ), 0)).where(
            LedgerEntry.account_id == "salary-ledger",
            LedgerEntry.direction == "credit",
        )
    ) or 0
    salary_debits = db.scalar(select(func.coalesce(func.sum(
        LedgerEntry.amount_kobo
    ), 0)).where(
        LedgerEntry.account_id == "salary-ledger",
        LedgerEntry.direction == "debit",
    )) or 0
    assert salary_balance - salary_debits == 10000
