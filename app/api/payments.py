import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.core.config import settings
from app.db import get_db
from app.models import LedgerAccount, ProviderWebhookEvent, SalaryAccount, UserProfile
from app.providers.paystack import PaystackProviderError, paystack
from app.services.audit import record_audit_event
from app.services.provider_webhooks import (
    WebhookVerificationError,
    normalize_paystack_event,
    protect_webhook_data,
    verify_paystack_test_signature,
)

router = APIRouter(tags=["payments and provider events"])
_MAX_PAYSTACK_WEBHOOK_BYTES = 1024 * 1024


class SalaryAccountProvisionRequest(BaseModel):
    consent_to_salary_account: Literal[True]


def _paystack_test_identity(profile_id: str) -> dict[str, str]:
    """Return stable synthetic contact data; never send a user's contact details."""
    identifier = hashlib.sha256(profile_id.encode("utf-8")).hexdigest()[:32]
    return {
        "email": f"paysplit-{identifier}@example.com",
        "first_name": "PaySplit",
        "last_name": "Test User",
        # This public Paystack sample number is used only with test credentials.
        "phone": "+2348123456789",
    }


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
    if account.status != "active":
        return {"status": account.status, "account": None}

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


@router.post("/salary-account/provision", status_code=202)
def provision_salary_account(
    payload: SalaryAccountProvisionRequest,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Request a test-mode DVA; account stays pending until signed assignment event."""
    if not profile.email_verified or profile.kyc_status != "approved":
        raise HTTPException(status_code=403, detail="Verified email and approved KYC are required")

    account = db.scalar(
        select(SalaryAccount)
        .where(SalaryAccount.user_id == profile.id)
        .with_for_update()
    )
    if account and account.status == "active":
        raise HTTPException(status_code=409, detail="A salary account is already active")
    if account and account.status in {"pending", "provisioning"}:
        return {"status": "pending", "message": "Salary account provisioning is already in progress."}
    if account and account.status not in {"provisioning_failed", "assignment_failed"}:
        raise HTTPException(status_code=409, detail="Salary account provisioning needs support")
    if account and account.status in {"provisioning_failed", "assignment_failed"}:
        account.status = "provisioning"
        db.commit()

    if account is None:
        # Persist the per-user provisioning lock before making provider calls.
        # A retry can recover the customer by email if the previous request timed out.
        account = SalaryAccount(
            user_id=profile.id,
            provider="paystack",
            provider_account_id=f"setup:{profile.id}",
            bank_name="Pending assignment",
            account_number="",
            account_name="Pending assignment",
            status="provisioning",
        )
        db.add(account)
        try:
            db.flush()
        except IntegrityError as error:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Salary account provisioning is already in progress",
            ) from error
        db.add(LedgerAccount(
            user_id=profile.id,
            account_type="salary_collection",
            reference_id=account.id,
            currency="NGN",
        ))
        record_audit_event(
            db,
            user_id=profile.id,
            action="salary_account.provisioning_requested",
            entity_type="salary_account",
            entity_id=account.id,
            details={"provider": "paystack", "consent": True},
        )
        db.commit()
        db.refresh(account)

    try:
        test_identity = _paystack_test_identity(profile.id)
        customer = (
            paystack.fetch_customer(account.provider_customer_code)
            if account.provider_customer_code
            else None
        )
        if customer is None:
            try:
                customer = paystack.fetch_customer(test_identity["email"])
            except PaystackProviderError as error:
                if error.status_code != 404:
                    raise
                customer = paystack.create_customer(
                    email=test_identity["email"],
                    first_name=test_identity["first_name"],
                    last_name=test_identity["last_name"],
                    phone=test_identity["phone"],
                )

        customer_code = customer.get("customer_code")
        if not isinstance(customer_code, str) or not customer_code:
            raise PaystackProviderError("Paystack customer response is incomplete")
        if account.provider_customer_code not in {None, customer_code}:
            raise PaystackProviderError("Paystack customer does not match this profile")
        account.provider_customer_code = customer_code
        account.status = "pending"
        db.commit()

        dedicated = customer.get("dedicated_account")
        if not isinstance(dedicated, dict) or not dedicated.get("account_number"):
            dedicated = paystack.create_dedicated_account(customer_code)

        account_id = dedicated.get("id")
        account_number = dedicated.get("account_number")
        bank = dedicated.get("bank")
        if not isinstance(account_number, str) or not isinstance(bank, dict):
            raise PaystackProviderError("Paystack dedicated account response is incomplete")
        if account.provider_account_id.startswith("setup:") and account_id is not None:
            account.provider_account_id = str(account_id)
        account.bank_name = str(bank.get("name") or "Paystack")[:100]
        account.account_number = account_number[:20]
        account.account_name = str(dedicated.get("account_name") or "PaySplit salary account")[:160]
        # Preserve assignment events that the worker may have reconciled while
        # this request was waiting for Paystack's response.
        if account.status not in {"active", "assignment_failed"}:
            account.status = "pending"
        db.commit()
        db.refresh(account)
        if account.status == "active":
            return {
                "status": "active",
                "message": "Salary account assignment completed.",
            }
        if account.status == "assignment_failed":
            return {
                "status": "assignment_failed",
                "message": "Salary account assignment failed. Retry setup or contact support.",
            }
        return {"status": "pending", "message": "Salary account assignment is processing."}
    except PaystackProviderError as error:
        db.rollback()
        failed_account = db.scalar(
            select(SalaryAccount).where(SalaryAccount.user_id == profile.id)
        )
        if failed_account is not None and failed_account.status in {"provisioning", "pending"}:
            failed_account.status = "provisioning_failed"
            db.commit()
        raise HTTPException(status_code=502, detail=str(error)) from error


@router.post("/webhooks/paystack", status_code=200)
async def receive_paystack_webhook(
    request: Request,
    paystack_signature: str | None = Header(default=None, alias="Paystack-Signature"),
    x_paystack_signature: str | None = Header(default=None, alias="X-Paystack-Signature"),
    db: Session = Depends(get_db),
):
    """Verify and queue a test-mode event; the worker performs reconciliation."""
    body_chunks = []
    body_size = 0
    async for chunk in request.stream():
        body_size += len(chunk)
        if body_size > _MAX_PAYSTACK_WEBHOOK_BYTES:
            raise HTTPException(status_code=413, detail="Webhook body is too large")
        body_chunks.append(chunk)
    raw_body = b"".join(body_chunks)
    try:
        signature = paystack_signature or x_paystack_signature
        if (
            paystack_signature
            and paystack_signature.startswith("t=")
            and not settings.paystack_webhook_signing_secrets
            and x_paystack_signature
        ):
            signature = x_paystack_signature
        verify_paystack_test_signature(
            raw_body,
            signature,
            settings.paystack_secret_key,
            signing_secret=settings.paystack_webhook_signing_secrets,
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

    processing_status = "awaiting_reconciliation" if event.event_type in {
        "charge.success",
        "dedicatedaccount.assign.success",
        "dedicatedaccount.assign.failed",
        "transfer.success",
        "transfer.failed",
        "transfer.reversed",
    } else "recorded_unhandled"
    record = ProviderWebhookEvent(
        provider=event.provider,
        event_key=event.event_key,
        event_type=event.event_type,
        external_reference=event.external_reference,
        amount_kobo=event.amount_kobo,
        currency=event.currency,
        payload_sha256=event.payload_sha256,
        normalized_data=protect_webhook_data(event.normalized_data),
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

    return {
        "accepted": True,
        "duplicate": False,
        "processing_status": processing_status,
    }
