from datetime import datetime, timedelta, timezone
import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from jose import JWTError, jwt
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db
from app.models import (
    AuditLog,
    Beneficiary,
    BeneficiaryPayout,
    LedgerTransaction,
    ProviderWebhookEvent,
    SalaryAccount,
    SplitRun,
    SplitRunItem,
    SplitRuleRecord,
    UserProfile,
    Wallet,
)
from app.services.audit import record_audit_event

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


def _admin_token(email: str) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": email,
        "role": "admin",
        "token_type": "admin_access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.admin_token_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def current_admin(authorization: Annotated[str | None, Header()] = None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Admin bearer token required")
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require_sub": True, "require_exp": True},
        )
    except JWTError as error:
        raise HTTPException(status_code=401, detail="Invalid or expired admin token") from error
    if payload.get("role") != "admin" or payload.get("token_type") != "admin_access":
        raise HTTPException(status_code=403, detail="Admin access required")
    return {"email": payload["sub"], "role": "admin"}


def _audit_admin(db: Session, admin: dict, action: str, entity_type: str) -> None:
    record_audit_event(
        db,
        user_id=None,
        actor_type="admin",
        action=action,
        entity_type=entity_type,
        details={"admin_email": admin["email"]},
    )
    db.commit()


def _pagination(limit: int, offset: int) -> None:
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-100 and offset cannot be negative")


def _masked(value: str) -> str:
    return "*" * max(0, len(value) - 4) + value[-4:]


@router.post("/auth/login")
def admin_login(payload: AdminLoginRequest, db: Session = Depends(get_db)):
    configured_email = settings.admin_email
    configured_password = settings.admin_password
    if not configured_email or not configured_password:
        raise HTTPException(status_code=503, detail="Admin credentials are not configured")
    email_matches = hmac.compare_digest(payload.email.lower(), configured_email.lower())
    password_matches = hmac.compare_digest(payload.password, configured_password)
    if not (email_matches and password_matches):
        raise HTTPException(status_code=401, detail="Invalid admin credentials")

    admin = {"email": configured_email, "role": "admin"}
    _audit_admin(db, admin, "admin.login_succeeded", "admin_session")
    return {
        "access_token": _admin_token(configured_email),
        "token_type": "bearer",
        "expires_in": settings.admin_token_minutes * 60,
        "admin": {"email": configured_email, "role": "admin"},
    }


@router.get("/me")
def admin_profile(admin: dict = Depends(current_admin), db: Session = Depends(get_db)):
    _audit_admin(db, admin, "admin.profile_viewed", "admin_profile")
    return {"email": admin["email"], "role": admin["role"]}


@router.get("/dashboard")
def admin_dashboard(admin: dict = Depends(current_admin), db: Session = Depends(get_db)):
    result = {
        "users": db.scalar(select(func.count()).select_from(UserProfile)) or 0,
        "verified_users": db.scalar(
            select(func.count()).select_from(UserProfile).where(UserProfile.email_verified.is_(True))
        ) or 0,
        "approved_kyc_users": db.scalar(
            select(func.count()).select_from(UserProfile).where(UserProfile.kyc_status == "approved")
        ) or 0,
        "salary_accounts": db.scalar(select(func.count()).select_from(SalaryAccount)) or 0,
        "active_salary_accounts": db.scalar(
            select(func.count()).select_from(SalaryAccount).where(SalaryAccount.status == "active")
        ) or 0,
        "wallets": db.scalar(select(func.count()).select_from(Wallet)) or 0,
        "beneficiaries": db.scalar(select(func.count()).select_from(Beneficiary)) or 0,
        "split_rules": db.scalar(select(func.count()).select_from(SplitRuleRecord)) or 0,
        "split_runs": db.scalar(select(func.count()).select_from(SplitRun)) or 0,
        "pending_provider_events": db.scalar(
            select(func.count()).select_from(ProviderWebhookEvent).where(
                ProviderWebhookEvent.processing_status.in_(
                    ["awaiting_reconciliation", "awaiting_account_mapping"]
                )
            )
        ) or 0,
        "provider_events_with_retries": db.scalar(
            select(func.count()).select_from(ProviderWebhookEvent).where(
                ProviderWebhookEvent.retry_count > 0,
                ProviderWebhookEvent.processing_status.in_(
                    ["awaiting_reconciliation", "awaiting_account_mapping"]
                ),
            )
        ) or 0,
        "pending_beneficiary_payouts": db.scalar(
            select(func.count()).select_from(BeneficiaryPayout).where(
                BeneficiaryPayout.status.in_(["pending", "transfer_initiated"])
            )
        ) or 0,
        "beneficiary_payouts_with_retries": db.scalar(
            select(func.count()).select_from(BeneficiaryPayout).where(
                BeneficiaryPayout.retry_count > 0,
                BeneficiaryPayout.status.in_(["pending", "transfer_initiated"]),
            )
        ) or 0,
    }
    _audit_admin(db, admin, "admin.dashboard_viewed", "dashboard")
    return result


@router.get("/provider-work")
def admin_provider_work(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    """Show queued provider work without returning webhook payloads or bank details."""
    _pagination(limit, offset)
    pending_statuses = ["awaiting_reconciliation", "awaiting_account_mapping"]
    events = db.scalars(
        select(ProviderWebhookEvent)
        .where(ProviderWebhookEvent.processing_status.in_(pending_statuses))
        .order_by(ProviderWebhookEvent.received_at, ProviderWebhookEvent.id)
        .limit(limit)
        .offset(offset)
    ).all()
    payouts = db.scalars(
        select(BeneficiaryPayout)
        .where(BeneficiaryPayout.status.in_(["pending", "transfer_initiated"]))
        .order_by(BeneficiaryPayout.created_at, BeneficiaryPayout.id)
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.provider_work_viewed", "provider_work")
    return {
        "events": [
            {
                "id": event.id,
                "event_type": event.event_type,
                "external_reference": event.external_reference,
                "processing_status": event.processing_status,
                "retry_count": event.retry_count,
                "next_attempt_at": event.next_attempt_at,
                "last_error_code": event.last_error_code,
                "received_at": event.received_at,
            }
            for event in events
        ],
        "payouts": [
            {
                "id": payout.id,
                "split_run_item_id": payout.split_run_item_id,
                "provider_reference": payout.provider_reference,
                "amount_kobo": payout.amount_kobo,
                "status": payout.status,
                "retry_count": payout.retry_count,
                "next_attempt_at": payout.next_attempt_at,
                "last_error_code": payout.last_error_code,
                "created_at": payout.created_at,
            }
            for payout in payouts
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/users")
def admin_list_users(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    users = db.scalars(
        select(UserProfile).order_by(UserProfile.created_at.desc()).limit(limit).offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.users_listed", "user_profiles")
    return {
        "items": [
            {
                "id": item.id,
                "email": item.email,
                "first_name": item.first_name,
                "last_name": item.last_name,
                "email_verified": item.email_verified,
                "kyc_status": item.kyc_status,
                "expected_salary_day": item.expected_salary_day,
                "created_at": item.created_at,
            }
            for item in users
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/salary-accounts")
def admin_list_salary_accounts(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(SalaryAccount, UserProfile)
        .join(UserProfile, UserProfile.id == SalaryAccount.user_id)
        .order_by(SalaryAccount.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.salary_accounts_listed", "salary_accounts")
    return {
        "items": [
            {
                "id": account.id,
                "user_id": account.user_id,
                "user_email": user.email,
                "provider": account.provider,
                "provider_account_id": account.provider_account_id,
                "bank_name": account.bank_name,
                "account_number": _masked(account.account_number),
                "account_name": account.account_name,
                "status": account.status,
                "created_at": account.created_at,
            }
            for account, user in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/transactions")
def admin_list_transactions(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(LedgerTransaction, UserProfile)
        .join(UserProfile, UserProfile.id == LedgerTransaction.user_id)
        .order_by(LedgerTransaction.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.transactions_listed", "ledger_transactions")
    return {
        "items": [
            {
                "id": transaction.id,
                "user_id": transaction.user_id,
                "user_email": user.email,
                "type": transaction.transaction_type,
                "external_reference": transaction.external_reference,
                "status": transaction.status,
                "created_at": transaction.created_at,
            }
            for transaction, user in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/wallets")
def admin_list_wallets(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(Wallet, UserProfile)
        .join(UserProfile, UserProfile.id == Wallet.user_id)
        .order_by(Wallet.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.wallets_listed", "wallets")
    return {
        "items": [
            {
                "id": wallet.id,
                "user_id": wallet.user_id,
                "user_email": user.email,
                "name": wallet.name,
                "category": wallet.category,
                "target_amount_kobo": wallet.target_amount_kobo,
                "created_at": wallet.created_at,
            }
            for wallet, user in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/beneficiaries")
def admin_list_beneficiaries(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(Beneficiary, UserProfile)
        .join(UserProfile, UserProfile.id == Beneficiary.user_id)
        .order_by(Beneficiary.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.beneficiaries_listed", "beneficiaries")
    return {
        "items": [
            {
                "id": beneficiary.id,
                "user_id": beneficiary.user_id,
                "user_email": user.email,
                "name": beneficiary.name,
                "category": beneficiary.category,
                "bank_code": beneficiary.bank_code,
                "account_number": _masked(beneficiary.account_number),
                "account_name": beneficiary.account_name,
                "created_at": beneficiary.created_at,
            }
            for beneficiary, user in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/split-rules")
def admin_list_split_rules(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(SplitRuleRecord, UserProfile)
        .join(UserProfile, UserProfile.id == SplitRuleRecord.user_id)
        .order_by(SplitRuleRecord.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    _audit_admin(db, admin, "admin.split_rules_listed", "split_rules")
    return {
        "items": [
            {
                "id": rule.id,
                "user_id": rule.user_id,
                "user_email": user.email,
                "destination_type": rule.destination_type,
                "destination_id": rule.destination_id,
                "method": rule.method,
                "fixed_amount_kobo": rule.fixed_amount_kobo,
                "percentage": str(rule.percentage) if rule.percentage is not None else None,
                "priority": rule.priority,
                "is_active": rule.is_active,
                "created_at": rule.created_at,
            }
            for rule, user in rows
        ],
        "limit": limit,
        "offset": offset,
    }


@router.get("/split-runs")
def admin_list_split_runs(
    limit: int = 50,
    offset: int = 0,
    admin: dict = Depends(current_admin),
    db: Session = Depends(get_db),
):
    _pagination(limit, offset)
    rows = db.execute(
        select(SplitRun, UserProfile)
        .join(UserProfile, UserProfile.id == SplitRun.user_id)
        .order_by(SplitRun.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = []
    for run, user in rows:
        run_items = db.scalars(
            select(SplitRunItem)
            .where(SplitRunItem.split_run_id == run.id)
            .order_by(SplitRunItem.priority, SplitRunItem.created_at)
        ).all()
        items.append({
            "id": run.id,
            "user_id": run.user_id,
            "user_email": user.email,
            "salary_transaction_id": run.salary_transaction_id,
            "salary_amount_kobo": run.salary_amount_kobo,
            "allocated_kobo": run.allocated_kobo,
            "remaining_kobo": run.remaining_kobo,
            "status": run.status,
            "created_at": run.created_at,
            "outcomes": [
                {
                    "rule_id": item.rule_id,
                    "destination_type": item.destination_type,
                    "destination_id": item.destination_id,
                    "requested_kobo": item.requested_kobo,
                    "available_kobo": item.available_kobo,
                    "status": item.status,
                }
                for item in run_items
            ],
        })
    _audit_admin(db, admin, "admin.split_runs_listed", "split_runs")
    return {"items": items, "limit": limit, "offset": offset}
