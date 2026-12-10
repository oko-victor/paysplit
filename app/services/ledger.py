from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LedgerAccount, LedgerEntry, LedgerTransaction


class LedgerValidationError(ValueError):
    pass


@dataclass(frozen=True)
class EntryInput:
    account_id: str
    direction: str
    amount_kobo: int


def post_ledger_transaction(
    db: Session,
    *,
    user_id: str,
    transaction_type: str,
    idempotency_key: str,
    entries: list[EntryInput],
    external_reference: str | None = None,
    commit: bool = True,
) -> LedgerTransaction:
    """Post an immutable, balanced double-entry transaction exactly once."""
    if not idempotency_key or len(idempotency_key) > 120:
        raise LedgerValidationError("A valid idempotency key is required")
    if external_reference is not None and len(external_reference) > 120:
        raise LedgerValidationError("External reference cannot exceed 120 characters")

    if len(entries) < 2:
        raise LedgerValidationError("A ledger transaction requires at least two entries")

    debit_total = 0
    credit_total = 0
    account_ids = {entry.account_id for entry in entries}
    accounts = db.scalars(
        select(LedgerAccount).where(
            LedgerAccount.id.in_(account_ids),
            LedgerAccount.user_id == user_id,
        )
    ).all()
    accounts_by_id = {account.id: account for account in accounts}
    if len(accounts_by_id) != len(account_ids):
        raise LedgerValidationError("Every ledger account must belong to the user")

    currencies = {account.currency for account in accounts}
    if len(currencies) != 1:
        raise LedgerValidationError("A ledger transaction cannot mix currencies")

    for entry in entries:
        if entry.direction not in {"debit", "credit"}:
            raise LedgerValidationError("Entry direction must be debit or credit")
        if isinstance(entry.amount_kobo, bool) or not isinstance(entry.amount_kobo, int) or entry.amount_kobo <= 0:
            raise LedgerValidationError("Entry amount must be a positive integer number of kobo")
        if entry.direction == "debit":
            debit_total += entry.amount_kobo
        else:
            credit_total += entry.amount_kobo

    if debit_total != credit_total or debit_total == 0:
        raise LedgerValidationError("Ledger debits and credits must balance")

    existing = db.scalar(
        select(LedgerTransaction).where(LedgerTransaction.idempotency_key == idempotency_key)
    )
    if existing is not None:
        if existing.user_id != user_id:
            raise LedgerValidationError("Idempotency key already belongs to another user")
        existing_entries = db.execute(
            select(
                LedgerEntry.account_id,
                LedgerEntry.direction,
                LedgerEntry.amount_kobo,
                LedgerEntry.currency,
                LedgerAccount.currency,
            )
            .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
            .where(LedgerEntry.transaction_id == existing.id)
        ).all()
        requested_entries = [
            (entry.account_id, entry.direction, entry.amount_kobo)
            for entry in entries
        ]
        recorded_entries = [
            (account_id, direction, amount_kobo)
            for account_id, direction, amount_kobo, _entry_currency, _account_currency
            in existing_entries
        ]
        same_request = (
            existing.transaction_type == transaction_type
            and existing.external_reference == external_reference
            and len(existing_entries) == len(entries)
            and sorted(requested_entries) == sorted(recorded_entries)
            and all(
                entry_currency == account_currency
                for _account_id, _direction, _amount, entry_currency, account_currency
                in existing_entries
            )
        )
        if not same_request:
            raise LedgerValidationError(
                "Idempotency key was already used for a different ledger transaction"
            )
        return existing

    transaction = LedgerTransaction(
        user_id=user_id,
        transaction_type=transaction_type,
        external_reference=external_reference,
        idempotency_key=idempotency_key,
        status="successful",
    )
    db.add(transaction)
    db.flush()

    currency = next(iter(currencies))
    db.add_all([
        LedgerEntry(
            transaction_id=transaction.id,
            account_id=entry.account_id,
            direction=entry.direction,
            amount_kobo=entry.amount_kobo,
            currency=currency,
        )
        for entry in entries
    ])
    if commit:
        db.commit()
        db.refresh(transaction)
    else:
        db.flush()
    return transaction
