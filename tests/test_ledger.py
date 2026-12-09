import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import LedgerAccount, LedgerEntry
from app.services.ledger import EntryInput, LedgerValidationError, post_ledger_transaction


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        LedgerAccount(id="salary", user_id="user-1", account_type="salary", reference_id="salary", currency="NGN"),
        LedgerAccount(id="wallet", user_id="user-1", account_type="wallet", reference_id="wallet", currency="NGN"),
        LedgerAccount(id="other", user_id="user-2", account_type="wallet", reference_id="other", currency="NGN"),
    ])
    session.commit()
    yield session
    session.close()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_balanced_transaction_posts_entries(db):
    transaction = post_ledger_transaction(
        db,
        user_id="user-1",
        transaction_type="wallet_allocation",
        idempotency_key="allocation-1",
        entries=[
            EntryInput("salary", "debit", 2500),
            EntryInput("wallet", "credit", 2500),
        ],
    )
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == transaction.id)).all()
    assert transaction.status == "successful"
    assert len(entries) == 2
    assert sum(x.amount_kobo for x in entries if x.direction == "debit") == 2500
    assert sum(x.amount_kobo for x in entries if x.direction == "credit") == 2500


def test_unbalanced_transaction_is_rejected(db):
    with pytest.raises(LedgerValidationError, match="balance"):
        post_ledger_transaction(
            db,
            user_id="user-1",
            transaction_type="wallet_allocation",
            idempotency_key="allocation-2",
            entries=[EntryInput("salary", "debit", 2500), EntryInput("wallet", "credit", 2000)],
        )


def test_user_cannot_post_to_another_users_account(db):
    with pytest.raises(LedgerValidationError, match="belong"):
        post_ledger_transaction(
            db,
            user_id="user-1",
            transaction_type="wallet_allocation",
            idempotency_key="allocation-3",
            entries=[EntryInput("salary", "debit", 2500), EntryInput("other", "credit", 2500)],
        )


def test_idempotency_key_prevents_duplicate_posting(db):
    args = dict(
        user_id="user-1",
        transaction_type="wallet_allocation",
        idempotency_key="allocation-4",
        entries=[EntryInput("salary", "debit", 1000), EntryInput("wallet", "credit", 1000)],
    )
    first = post_ledger_transaction(db, **args)
    second = post_ledger_transaction(db, **args)
    assert first.id == second.id
    assert db.scalar(select(LedgerEntry).where(LedgerEntry.transaction_id == first.id)) is not None
    assert len(db.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == first.id)).all()) == 2
