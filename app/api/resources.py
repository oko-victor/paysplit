from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.db import get_db
from app.models import AuditLog, Beneficiary, LedgerAccount, LedgerEntry, LedgerTransaction, SplitRuleRecord, UserProfile, Wallet
from app.services.audit import record_audit_event

router = APIRouter(tags=["user resources"])


class ProfileUpdate(BaseModel):
    expected_salary_day: int | None = Field(default=None, ge=1, le=31)
    auto_split_enabled: bool | None = None


class WalletCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=1000)
    target_amount_kobo: int | None = Field(default=None, gt=0)


class WalletUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    category: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=1000)
    target_amount_kobo: int | None = Field(default=None, gt=0)


class BeneficiaryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=40)
    bank_code: str = Field(min_length=1, max_length=20)
    account_number: str = Field(min_length=10, max_length=20, pattern=r"^[0-9]+$")
    account_name: str | None = Field(default=None, max_length=160)
    narration: str | None = Field(default=None, max_length=160)


class BeneficiaryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    category: str | None = Field(default=None, min_length=1, max_length=40)
    bank_code: str | None = Field(default=None, min_length=1, max_length=20)
    account_number: str | None = Field(default=None, min_length=10, max_length=20, pattern=r"^[0-9]+$")
    account_name: str | None = Field(default=None, max_length=160)
    narration: str | None = Field(default=None, max_length=160)


class SplitRuleCreate(BaseModel):
    destination_type: Literal["wallet", "beneficiary"]
    destination_id: str = Field(min_length=1, max_length=36)
    method: Literal["fixed", "percentage"]
    fixed_amount_kobo: int | None = Field(default=None, gt=0)
    percentage: Decimal | None = Field(default=None, gt=0, le=100)
    priority: int = Field(ge=1, le=10)
    is_active: bool = True


class SplitRuleUpdate(BaseModel):
    method: Literal["fixed", "percentage"] | None = None
    fixed_amount_kobo: int | None = Field(default=None, gt=0)
    percentage: Decimal | None = Field(default=None, gt=0, le=100)
    priority: int | None = Field(default=None, ge=1, le=10)
    is_active: bool | None = None


@router.get("/profile")
def get_profile(profile: UserProfile = Depends(current_profile)):
    return {
        "id": profile.id,
        "email": profile.email,
        "first_name": profile.first_name,
        "last_name": profile.last_name,
        "email_verified": profile.email_verified,
        "kyc_status": profile.kyc_status,
        "expected_salary_day": profile.expected_salary_day,
        "auto_split_enabled": profile.auto_split_enabled,
    }


@router.patch("/profile")
def update_profile(
    payload: ProfileUpdate,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    values: dict = {}
    if payload.expected_salary_day is not None:
        values["expected_salary_day"] = payload.expected_salary_day
    if payload.auto_split_enabled is not None:
        values["auto_split_enabled"] = payload.auto_split_enabled
    if values:
        db.execute(
            update(UserProfile)
            .where(UserProfile.id == profile.id)
            .values(**values)
        )
        record_audit_event(db, user_id=profile.id, action="profile.updated", entity_type="profile", entity_id=profile.id, details={"changed_fields": sorted(values)})
        db.commit()
    if payload.expected_salary_day is not None:
        profile.expected_salary_day = payload.expected_salary_day
    if payload.auto_split_enabled is not None:
        profile.auto_split_enabled = payload.auto_split_enabled
    return get_profile(profile)


def _wallet_dict(item: Wallet):
    return {
        "id": item.id, "name": item.name, "category": item.category,
        "description": item.description, "target_amount_kobo": item.target_amount_kobo,
        "created_at": item.created_at,
    }


def _beneficiary_dict(item: Beneficiary):
    return {
        "id": item.id, "name": item.name, "category": item.category,
        "bank_code": item.bank_code,
        "account_number": "*" * max(0, len(item.account_number) - 4) + item.account_number[-4:],
        "account_name": item.account_name, "narration": item.narration,
        "created_at": item.created_at,
    }


def _rule_dict(item: SplitRuleRecord):
    return {
        "id": item.id, "destination_type": item.destination_type,
        "destination_id": item.destination_id, "method": item.method,
        "fixed_amount_kobo": item.fixed_amount_kobo,
        "percentage": str(item.percentage) if item.percentage is not None else None,
        "priority": item.priority, "is_active": item.is_active,
        "created_at": item.created_at,
    }


@router.post("/wallets", status_code=201)
def create_wallet(
    payload: WalletCreate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = Wallet(user_id=profile.id, **payload.model_dump())
    db.add(item)
    db.flush()
    db.add(LedgerAccount(
        user_id=profile.id,
        account_type="wallet",
        reference_id=item.id,
        currency="NGN",
    ))
    record_audit_event(db, user_id=profile.id, action="wallet.created", entity_type="wallet", entity_id=item.id)
    db.commit()
    db.refresh(item)
    return _wallet_dict(item)


@router.get("/wallets")
def list_wallets(profile: UserProfile = Depends(current_profile), db: Session = Depends(get_db)):
    items = db.scalars(select(Wallet).where(Wallet.user_id == profile.id).order_by(Wallet.created_at)).all()
    return {"items": [_wallet_dict(item) for item in items]}


@router.get("/wallets/{wallet_id}/balance")
def get_wallet_balance(
    wallet_id: str,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    wallet = db.scalar(select(Wallet).where(
        Wallet.id == wallet_id, Wallet.user_id == profile.id
    ))
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")
    account = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == profile.id,
        LedgerAccount.account_type == "wallet",
        LedgerAccount.reference_id == wallet.id,
        LedgerAccount.currency == "NGN",
    ))
    if account is None:
        return {"wallet_id": wallet.id, "balance_kobo": 0, "currency": "NGN"}
    totals = db.execute(
        select(LedgerEntry.direction, func.coalesce(func.sum(LedgerEntry.amount_kobo), 0))
        .where(LedgerEntry.account_id == account.id, LedgerEntry.currency == "NGN")
        .group_by(LedgerEntry.direction)
    ).all()
    credits = sum(int(total or 0) for direction, total in totals if direction == "credit")
    debits = sum(int(total or 0) for direction, total in totals if direction == "debit")
    return {
        "wallet_id": wallet.id,
        "balance_kobo": credits - debits,
        "currency": "NGN",
    }


@router.patch("/wallets/{wallet_id}")
def update_wallet(
    wallet_id: str, payload: WalletUpdate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == profile.id))
    if item is None:
        raise HTTPException(status_code=404, detail="Wallet not found")
    changes = payload.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(item, key, value)
    record_audit_event(db, user_id=profile.id, action="wallet.updated", entity_type="wallet", entity_id=item.id, details={"changed_fields": sorted(changes)})
    db.commit()
    db.refresh(item)
    return _wallet_dict(item)


@router.delete("/wallets/{wallet_id}", status_code=204)
def delete_wallet(
    wallet_id: str, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == profile.id))
    if item is None:
        raise HTTPException(status_code=404, detail="Wallet not found")
    rule = db.scalar(select(SplitRuleRecord).where(
        SplitRuleRecord.user_id == profile.id,
        SplitRuleRecord.destination_type == "wallet",
        SplitRuleRecord.destination_id == wallet_id,
    ))
    if rule:
        raise HTTPException(status_code=409, detail="Delete the wallet's split rule before deleting this wallet")
    record_audit_event(db, user_id=profile.id, action="wallet.deleted", entity_type="wallet", entity_id=item.id)
    db.delete(item)
    db.commit()
    return Response(status_code=204)


@router.post("/beneficiaries", status_code=201)
def create_beneficiary(
    payload: BeneficiaryCreate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = Beneficiary(user_id=profile.id, **payload.model_dump())
    db.add(item)
    db.flush()
    record_audit_event(db, user_id=profile.id, action="beneficiary.created", entity_type="beneficiary", entity_id=item.id)
    db.commit()
    db.refresh(item)
    return _beneficiary_dict(item)


@router.get("/beneficiaries")
def list_beneficiaries(profile: UserProfile = Depends(current_profile), db: Session = Depends(get_db)):
    items = db.scalars(select(Beneficiary).where(Beneficiary.user_id == profile.id).order_by(Beneficiary.created_at)).all()
    return {"items": [_beneficiary_dict(item) for item in items]}


@router.patch("/beneficiaries/{beneficiary_id}")
def update_beneficiary(
    beneficiary_id: str, payload: BeneficiaryUpdate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Beneficiary).where(
        Beneficiary.id == beneficiary_id, Beneficiary.user_id == profile.id
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="Beneficiary not found")
    changes = payload.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(item, key, value)
    record_audit_event(db, user_id=profile.id, action="beneficiary.updated", entity_type="beneficiary", entity_id=item.id, details={"changed_fields": sorted(changes)})
    db.commit()
    db.refresh(item)
    return _beneficiary_dict(item)


@router.delete("/beneficiaries/{beneficiary_id}", status_code=204)
def delete_beneficiary(
    beneficiary_id: str, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Beneficiary).where(
        Beneficiary.id == beneficiary_id, Beneficiary.user_id == profile.id
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="Beneficiary not found")
    rule = db.scalar(select(SplitRuleRecord).where(
        SplitRuleRecord.user_id == profile.id,
        SplitRuleRecord.destination_type == "beneficiary",
        SplitRuleRecord.destination_id == beneficiary_id,
    ))
    if rule:
        raise HTTPException(status_code=409, detail="Delete the beneficiary's split rule before deleting this beneficiary")
    record_audit_event(db, user_id=profile.id, action="beneficiary.deleted", entity_type="beneficiary", entity_id=item.id)
    db.delete(item)
    db.commit()
    return Response(status_code=204)


def _validate_destination(db: Session, profile_id: str, kind: str, destination_id: str):
    model = Wallet if kind == "wallet" else Beneficiary
    item = db.scalar(select(model).where(model.id == destination_id, model.user_id == profile_id))
    if item is None:
        raise HTTPException(status_code=404, detail=f"{kind.title()} destination not found")


def _validate_rule_values(method: str, fixed_amount_kobo: int | None, percentage: Decimal | None):
    if method == "fixed" and (fixed_amount_kobo is None or fixed_amount_kobo <= 0 or percentage is not None):
        raise HTTPException(status_code=422, detail="Fixed rules require a positive fixed_amount_kobo only")
    if method == "percentage" and (percentage is None or percentage <= 0 or percentage > 100 or fixed_amount_kobo is not None):
        raise HTTPException(status_code=422, detail="Percentage rules require percentage from 0 to 100 only")


@router.post("/split-rules", status_code=201)
def create_split_rule(
    payload: SplitRuleCreate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    _validate_destination(db, profile.id, payload.destination_type, payload.destination_id)
    _validate_rule_values(payload.method, payload.fixed_amount_kobo, payload.percentage)
    item = SplitRuleRecord(user_id=profile.id, **payload.model_dump())
    db.add(item)
    try:
        db.flush()
        record_audit_event(db, user_id=profile.id, action="split_rule.created", entity_type="split_rule", entity_id=item.id)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="A split rule already exists for this destination") from error
    db.refresh(item)
    return _rule_dict(item)


@router.get("/split-rules")
def list_split_rules(profile: UserProfile = Depends(current_profile), db: Session = Depends(get_db)):
    items = db.scalars(select(SplitRuleRecord).where(SplitRuleRecord.user_id == profile.id).order_by(
        SplitRuleRecord.priority, SplitRuleRecord.created_at
    )).all()
    return {"items": [_rule_dict(item) for item in items]}


@router.patch("/split-rules/{rule_id}")
def update_split_rule(
    rule_id: str, payload: SplitRuleUpdate, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(SplitRuleRecord).where(
        SplitRuleRecord.id == rule_id, SplitRuleRecord.user_id == profile.id
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="Split rule not found")
    changes = payload.model_dump(exclude_unset=True)
    method = changes.get("method", item.method)
    fixed = changes.get("fixed_amount_kobo", item.fixed_amount_kobo)
    percentage = changes.get("percentage", item.percentage)
    _validate_rule_values(method, fixed, percentage)
    for key, value in changes.items():
        setattr(item, key, value)
    record_audit_event(db, user_id=profile.id, action="split_rule.updated", entity_type="split_rule", entity_id=item.id, details={"changed_fields": sorted(changes)})
    db.commit()
    db.refresh(item)
    return _rule_dict(item)


@router.delete("/split-rules/{rule_id}", status_code=204)
def delete_split_rule(
    rule_id: str, profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(SplitRuleRecord).where(
        SplitRuleRecord.id == rule_id, SplitRuleRecord.user_id == profile.id
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="Split rule not found")
    record_audit_event(db, user_id=profile.id, action="split_rule.deleted", entity_type="split_rule", entity_id=item.id)
    db.delete(item)
    db.commit()
    return Response(status_code=204)



@router.get("/wallets/{wallet_id}/activity")
def list_wallet_activity(
    wallet_id: str,
    limit: int = 50,
    offset: int = 0,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Return ledger entries affecting one of the authenticated user's wallets."""
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-100 and offset cannot be negative")

    wallet = db.scalar(select(Wallet).where(
        Wallet.id == wallet_id, Wallet.user_id == profile.id
    ))
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")

    account = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == profile.id,
        LedgerAccount.account_type == "wallet",
        LedgerAccount.reference_id == wallet.id,
        LedgerAccount.currency == "NGN",
    ))
    if account is None:
        return {"items": [], "limit": limit, "offset": offset}

    rows = db.execute(
        select(LedgerEntry, LedgerTransaction)
        .join(LedgerTransaction, LedgerTransaction.id == LedgerEntry.transaction_id)
        .where(
            LedgerEntry.account_id == account.id,
            LedgerEntry.currency == "NGN",
            LedgerTransaction.user_id == profile.id,
        )
        .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()

    return {
        "items": [
            {
                "transaction_id": transaction.id,
                "type": transaction.transaction_type,
                "status": transaction.status,
                "direction": entry.direction,
                "amount_kobo": entry.amount_kobo,
                "currency": entry.currency,
                "created_at": entry.created_at,
            }
            for entry, transaction in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/transactions")
def list_transactions(
    limit: int = 50,
    offset: int = 0,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Return the authenticated user's ledger-backed transaction history."""
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-100 and offset cannot be negative")

    transactions = db.scalars(
        select(LedgerEntry.transaction_id)
        .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
        .where(LedgerAccount.user_id == profile.id)
        .group_by(LedgerEntry.transaction_id)
        .order_by(func.max(LedgerEntry.created_at).desc())
        .limit(limit)
        .offset(offset)
    ).all()

    if not transactions:
        return {"items": [], "limit": limit, "offset": offset}

    records = db.scalars(
        select(LedgerTransaction)
        .where(
            LedgerTransaction.id.in_(transactions),
            LedgerTransaction.user_id == profile.id,
        )
        .order_by(LedgerTransaction.created_at.desc())
    ).all()

    items = []
    for transaction in records:
        entries = db.execute(
            select(LedgerEntry, LedgerAccount)
            .join(LedgerAccount, LedgerAccount.id == LedgerEntry.account_id)
            .where(
                LedgerEntry.transaction_id == transaction.id,
                LedgerAccount.user_id == profile.id,
            )
            .order_by(LedgerEntry.created_at)
        ).all()
        items.append({
            "id": transaction.id,
            "type": transaction.transaction_type,
            "status": transaction.status,
            "created_at": transaction.created_at,
            "amount_kobo": sum(
                entry.amount_kobo for entry, _account in entries
                if entry.direction == "debit"
            ),
            "currency": entries[0][0].currency if entries else "NGN",
            "entries": [
                {
                    "account_type": account.account_type,
                    "direction": entry.direction,
                    "amount_kobo": entry.amount_kobo,
                    "currency": entry.currency,
                }
                for entry, account in entries
            ],
        })
    return {"items": items, "limit": limit, "offset": offset}


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = 50,
    offset: int = 0,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-100 and offset cannot be negative")
    events = db.scalars(
        select(AuditLog)
        .where(AuditLog.user_id == profile.id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "items": [
            {
                "id": event.id,
                "action": event.action,
                "entity_type": event.entity_type,
                "entity_id": event.entity_id,
                "details": event.details,
                "created_at": event.created_at,
            }
            for event in events
        ],
        "limit": limit,
        "offset": offset,
    }
