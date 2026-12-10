import csv
from io import BytesIO, StringIO

from fastapi import APIRouter, Depends, HTTPException, Response
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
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



@router.get("/statements.pdf")
def download_statement_pdf(
    limit: int = 500,
    offset: int = 0,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Export the user's ledger entries as a paginated PDF statement."""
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

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        rightMargin=28,
        leftMargin=28,
        topMargin=28,
        bottomMargin=28,
        title="PaySplit account statement",
        author="PaySplit",
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("PaySplit Account Statement", styles["Title"]),
        Paragraph(f"Account holder: {profile.first_name} {profile.last_name}", styles["Normal"]),
        Paragraph(f"Entries: {len(rows)} | Offset: {offset}", styles["Normal"]),
        Spacer(1, 14),
    ]
    data = [[
        "Transaction ID", "Type", "Status", "Date (UTC)",
        "Account", "Direction", "Amount (kobo)", "Currency",
    ]]
    for transaction, entry, account in rows:
        data.append([
            transaction.id,
            transaction.transaction_type,
            transaction.status,
            transaction.created_at.isoformat() if transaction.created_at else "",
            account.account_type,
            entry.direction,
            f"{entry.amount_kobo:,}",
            entry.currency,
        ])
    table = Table(data, repeatRows=1, colWidths=[115, 82, 65, 125, 85, 58, 82, 55])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E5F")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#B7C5CC")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F7")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(table)
    document.build(story)
    return Response(
        content=buffer.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="paysplit-statement.pdf"'},
    )
