import csv
from io import StringIO

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.db import get_db
from app.models import LedgerAccount, LedgerEntry, LedgerTransaction, UserProfile

router = APIRouter(tags=["receipts and statements"])


def _transaction_entries(db: Session, profile_id: str, transaction_id: str):
    return db.execute(
        select(LedgerEntry, LedgerAccount)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .where(
            LedgerEntry.transaction_id == transaction_id,
            LedgerAccount.user_id == profile_id,
        )
        .order_by(LedgerEntry.created_at, LedgerEntry.id)
    ).all()


@router.get("/transactions/{transaction_id}/receipt")
def get_transaction_receipt(
    transaction_id: str,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Return a ledger-backed receipt for one of the authenticated user's transactions."""
    transaction = db.scalar(
        select(LedgerTransaction).where(
            LedgerTransaction.id == transaction_id,
            LedgerTransaction.user_id == profile.id,
        )
    )
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction not found")

    entries = _transaction_entries(db, profile.id, transaction.id)
    if not entries:
        raise HTTPException(status_code=404, detail="Transaction receipt not found")

    debit_total = sum(
        entry.amount_kobo for entry, _account in entries if entry.direction == "debit"
    )
    currencies = {entry.currency for entry, _account in entries}
    return {
        "receipt_id": transaction.id,
        "transaction_id": transaction.id,
        "type": transaction.transaction_type,
        "status": transaction.status,
        "external_reference": transaction.external_reference,
        "created_at": transaction.created_at,
        "amount_kobo": debit_total,
        "currency": next(iter(currencies)) if len(currencies) == 1 else None,
        "entries": [
            {
                "account_type": account.account_type,
                "direction": entry.direction,
                "amount_kobo": entry.amount_kobo,
                "currency": entry.currency,
            }
            for entry, account in entries
        ],
    }


@router.get("/statements.csv")
def download_statement_csv(
    limit: int = 500,
    offset: int = 0,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Export the user's ledger entries as a CSV statement."""
    if limit < 1 or limit > 500 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-500 and offset cannot be negative")

    rows = db.execute(
        select(LedgerTransaction, LedgerEntry, LedgerAccount)
        .join(LedgerEntry, LedgerEntry.transaction_id == LedgerTransaction.id)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .where(
            LedgerTransaction.user_id == profile.id,
            LedgerAccount.user_id == profile.id,
        )
        .order_by(LedgerTransaction.created_at.desc(), LedgerEntry.created_at, LedgerEntry.id)
        .limit(limit)
        .offset(offset)
    ).all()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "transaction_id",
        "transaction_type",
        "status",
        "created_at",
        "account_type",
        "direction",
        "amount_kobo",
        "currency",
    ])
    for transaction, entry, account in rows:
        writer.writerow([
            transaction.id,
            transaction.transaction_type,
            transaction.status,
            transaction.created_at.isoformat() if transaction.created_at else "",
            account.account_type,
            entry.direction,
            entry.amount_kobo,
            entry.currency,
        ])

    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="paysplit-statement.csv"'},
    )
