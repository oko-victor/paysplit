from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.core.config import settings
from app.db import get_db
from app.models import PaymentIntent, ProviderWebhookEvent, SalaryAccount, UserProfile, new_id
from app.services.provider_webhooks import (
    WebhookVerificationError,
    normalize_paystack_event,
    verify_paystack_test_signature,
)
from app.services.reconciliation import reconcile_pending_events

router = APIRouter(tags=["payments and provider events"])


class CreatePaymentIntentPayload(BaseModel):
    amount_kobo: int = Field(gt=0, description="Deposit amount in kobo")
    currency: str = Field(default="NGN", min_length=3, max_length=3)


@router.post("/payment-intents", status_code=201)
def create_payment_intent(
    payload: CreatePaymentIntentPayload,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Register an expected salary deposit and return the reference to pay with."""
    account = db.scalar(select(SalaryAccount).where(
        SalaryAccount.user_id == profile.id, SalaryAccount.status == "active"
    ))
    if account is None:
        raise HTTPException(status_code=409, detail="An active salary account is required")

    intent = PaymentIntent(
        id=new_id(),
        user_id=profile.id,
        reference=f"PSPLIT-{new_id()}",
        amount_kobo=payload.amount_kobo,
        currency=payload.currency.upper(),
    )
    db.add(intent)
    db.commit()
    db.refresh(intent)
    return {
        "id": intent.id,
        "reference": intent.reference,
        "amount_kobo": intent.amount_kobo,
        "currency": intent.currency,
        "status": intent.status,
        "hint": (
            "Fund your salary account with this reference. When the provider "
            "delivers the charge.success webhook with this reference, the "
            "salary credit posts and your split runs automatically."
        ),
    }


@router.get("/payment-intents")
def list_payment_intents(
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    intents = db.scalars(
        select(PaymentIntent)
        .where(PaymentIntent.user_id == profile.id)
        .order_by(PaymentIntent.created_at.desc())
        .limit(100)
    ).all()
    return [
        {
            "id": intent.id,
            "reference": intent.reference,
            "amount_kobo": intent.amount_kobo,
            "currency": intent.currency,
            "status": intent.status,
            "created_at": intent.created_at.isoformat(),
            "confirmed_at": intent.confirmed_at.isoformat() if intent.confirmed_at else None,
        }
        for intent in intents
    ]


@router.get("/eligibility")
def get_financial_eligibility(
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Explain whether the profile currently meets the server-side eligibility checks."""
    account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == profile.id))
    blockers = []
    if not profile.email_verified:
        blockers.append("email_not_verified")
    if profile.kyc_status != "approved":
        blockers.append("identity_verification_not_approved")
    if account is None or account.status != "active":
        blockers.append("salary_account_not_active")
    return {
        "eligible": not blockers,
        "blockers": blockers,
        "salary_account_status": account.status if account else "not_provisioned",
    }


@router.get("/salary-account")
def get_salary_account(
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Return only a masked view of an already-provisioned salary account."""
    account = db.scalar(select(SalaryAccount).where(SalaryAccount.user_id == profile.id))
    if account is None:
        return {"status": "not_provisioned", "account": None}

    masked_number = (
        "*" * max(0, len(account.account_number) - 4) + account.account_number[-4:]
    )
    return {
        "status": account.status,
        "account": {
            "provider": account.provider,
            "bank_name": account.bank_name,
            "account_number": masked_number,
            "account_name": account.account_name,
            "currency": "NGN",
        },
    }


@router.post("/webhooks/paystack", status_code=202)
async def receive_paystack_webhook(
    request: Request,
    x_paystack_signature: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Verify and persist a test-mode webhook; never move money from a webhook alone."""
    raw_body = await request.body()
    try:
        verify_paystack_test_signature(
            raw_body, x_paystack_signature, settings.paystack_secret_key
        )
        event = normalize_paystack_event(raw_body)
    except WebhookVerificationError as error:
        status = 503 if "not configured" in str(error) else 400
        raise HTTPException(status_code=status, detail=str(error)) from error

    existing = db.scalar(
        select(ProviderWebhookEvent).where(
            ProviderWebhookEvent.provider == event.provider,
            ProviderWebhookEvent.event_key == event.event_key,
        )
    )
    if existing is not None:
        return {
            "accepted": True,
            "duplicate": True,
            "processing_status": existing.processing_status,
        }

    processing_status = (
        "awaiting_reconciliation"
        if event.event_type == "charge.success"
        else "recorded_unhandled"
    )
    record = ProviderWebhookEvent(
        provider=event.provider,
        event_key=event.event_key,
        event_type=event.event_type,
        external_reference=event.external_reference,
        amount_kobo=event.amount_kobo,
        currency=event.currency,
        payload_sha256=event.payload_sha256,
        processing_status=processing_status,
    )
    db.add(record)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # A concurrent delivery may have inserted the same provider event.
        existing = db.scalar(
            select(ProviderWebhookEvent).where(
                ProviderWebhookEvent.provider == event.provider,
                ProviderWebhookEvent.event_key == event.event_key,
            )
        )
        if existing is None:
            raise HTTPException(status_code=409, detail="Webhook could not be recorded")
        return {
            "accepted": True,
            "duplicate": True,
            "processing_status": existing.processing_status,
        }

    # New event: attempt reconciliation in this request. The background
    # scheduler retries any event that cannot be reconciled here.
    try:
        reconcile_pending_events(db)
    except Exception:  # pragma: no cover - scheduler will retry
        db.rollback()

    db.refresh(record)
    return {
        "accepted": True,
        "duplicate": False,
        "processing_status": record.processing_status,
    }
