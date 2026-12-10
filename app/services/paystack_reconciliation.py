"""Reconcile verified Paystack events into local account and ledger state."""

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    LedgerAccount,
    LedgerEntry,
    LedgerTransaction,
    Notification,
    BeneficiaryPayout,
    ProviderWebhookEvent,
    SalaryAccount,
    utc_now,
)
from app.providers.paystack import PaystackProviderError, paystack
from app.services.audit import record_audit_event
from app.services.ledger import EntryInput, LedgerValidationError, post_ledger_transaction
from app.services.paystack_payouts import process_beneficiary_payout
from app.services.provider_webhooks import restore_webhook_data


class PaystackReconciliationError(RuntimeError):
    pass


def _safe_event_data(data: dict) -> dict:
    sensitive_fields = {
        "receiver_account_number",
        "dedicated_account_number",
        "dedicated_account_name",
    }
    return {key: value for key, value in data.items() if key not in sensitive_fields}


def _reject(event: ProviderWebhookEvent, reason: str) -> None:
    event.processing_status = "rejected"
    event.normalized_data = _safe_event_data(event.normalized_data or {})
    event.normalized_data["rejection_reason"] = reason[:120]


def _process_assignment(db: Session, event: ProviderWebhookEvent) -> bool:
    data = restore_webhook_data(event.normalized_data or {})
    customer_code = data.get("customer_code")
    if not customer_code:
        _reject(event, "missing_customer_code")
        return True

    account = db.scalar(select(SalaryAccount).where(
        SalaryAccount.provider == "paystack",
        SalaryAccount.provider_customer_code == customer_code,
    ).with_for_update())
    if account is None:
        event.processing_status = "awaiting_account_mapping"
        event.next_attempt_at = utc_now() + timedelta(seconds=60)
        db.commit()
        return False

    if event.event_type == "dedicatedaccount.assign.failed":
        account.status = "assignment_failed"
        event.processing_status = "rejected"
        event.normalized_data = {"customer_code": customer_code}
        db.add(Notification(
            user_id=account.user_id,
            notification_type="salary_account.assignment_failed",
            title="Salary account setup needs attention",
            message="Paystack could not assign the test salary account. Contact support to retry setup.",
            data={"salary_account_id": account.id},
        ))
        record_audit_event(
            db,
            user_id=account.user_id,
            action="salary_account.assignment_failed",
            entity_type="salary_account",
            entity_id=account.id,
            details={"provider": "paystack"},
        )
        db.commit()
        return True

    provider_account_id = data.get("dedicated_account_id")
    account_number = data.get("dedicated_account_number")
    bank_name = data.get("dedicated_bank_name")
    account_name = data.get("dedicated_account_name")
    if not (
        provider_account_id
        and account_number
        and bank_name
        and account_name
        and data.get("dedicated_account_active")
        and data.get("dedicated_account_assigned")
    ):
        _reject(event, "incomplete_assignment_event")
        db.commit()
        return True

    if not account.provider_account_id.startswith("setup:") and account.provider_account_id != provider_account_id:
        _reject(event, "provider_account_id_mismatch")
        db.commit()
        return True
    if account.account_number and account.account_number != account_number:
        _reject(event, "account_number_mismatch")
        db.commit()
        return True

    account.provider_account_id = provider_account_id
    account.account_number = account_number[:20]
    account.account_name = account_name[:160]
    account.bank_name = bank_name[:100]
    account.status = "active"
    event.processing_status = "reconciled"
    event.normalized_data = {
        "customer_code": customer_code,
        "dedicated_account_id": provider_account_id,
    }
    db.add(Notification(
        user_id=account.user_id,
        notification_type="salary_account.activated",
        title="Salary account is ready",
        message="Your Paystack test salary account has been assigned and is ready for sandbox payments.",
        data={"salary_account_id": account.id},
    ))
    record_audit_event(
        db,
        user_id=account.user_id,
        action="salary_account.activated",
        entity_type="salary_account",
        entity_id=account.id,
        details={"provider": "paystack"},
    )
    db.commit()
    return True


def _process_charge(db: Session, event: ProviderWebhookEvent) -> bool:
    reference = event.external_reference
    webhook_data = restore_webhook_data(event.normalized_data or {})
    if not reference or not event.amount_kobo or event.currency != "NGN":
        _reject(event, "invalid_webhook_amount_currency_or_reference")
        db.commit()
        return True
    if webhook_data.get("authorization_channel") != "dedicated_nuban":
        _reject(event, "not_a_dedicated_account_payment")
        db.commit()
        return True

    try:
        verified = paystack.verify_transaction(reference)
    except PaystackProviderError as error:
        if error.retryable:
            raise PaystackReconciliationError(str(error)) from error
        _reject(event, "provider_transaction_verification_failed")
        db.commit()
        return True

    customer = verified.get("customer")
    authorization = verified.get("authorization")
    if not isinstance(customer, dict):
        customer = {}
    if not isinstance(authorization, dict):
        authorization = {}

    if (
        verified.get("status") != "success"
        or verified.get("domain") != "test"
        or verified.get("reference") != reference
        or verified.get("currency") != "NGN"
        or verified.get("amount") != event.amount_kobo
        or (
            webhook_data.get("provider_transaction_id") is not None
            and str(verified.get("id")) != webhook_data.get("provider_transaction_id")
        )
        or customer.get("customer_code") != webhook_data.get("customer_code")
    ):
        _reject(event, "verified_transaction_does_not_match_webhook")
        db.commit()
        return True

    channel = verified.get("channel") or authorization.get("channel")
    receiver_number = authorization.get("receiver_bank_account_number")
    if channel != "dedicated_nuban" or not receiver_number:
        _reject(event, "verified_transaction_is_not_for_a_dedicated_account")
        db.commit()
        return True

    salary_account = db.scalar(select(SalaryAccount).where(
        SalaryAccount.provider == "paystack",
        SalaryAccount.provider_customer_code == customer.get("customer_code"),
    ).with_for_update())
    if salary_account is None or salary_account.status != "active":
        event.processing_status = "awaiting_account_mapping"
        event.next_attempt_at = utc_now() + timedelta(seconds=60)
        db.commit()
        return False
    if receiver_number != salary_account.account_number:
        _reject(event, "receiver_account_does_not_match_user_salary_account")
        db.commit()
        return True

    salary_ledger = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == salary_account.user_id,
        LedgerAccount.account_type == "salary_collection",
        LedgerAccount.reference_id == salary_account.id,
        LedgerAccount.currency == "NGN",
    ).with_for_update())
    if salary_ledger is None:
        _reject(event, "salary_ledger_account_missing")
        db.commit()
        return True

    existing_transaction = db.scalar(select(LedgerTransaction).where(
        LedgerTransaction.external_reference == reference
    ))
    if existing_transaction is not None:
        if (
            existing_transaction.user_id != salary_account.user_id
            or existing_transaction.transaction_type != "salary_payin"
        ):
            _reject(event, "external_reference_already_used")
            db.commit()
            return True
        existing_salary_credit = db.scalar(
            select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
                LedgerEntry.transaction_id == existing_transaction.id,
                LedgerEntry.account_id == salary_ledger.id,
                LedgerEntry.direction == "credit",
                LedgerEntry.currency == "NGN",
            )
        )
        if int(existing_salary_credit or 0) != event.amount_kobo:
            _reject(event, "external_reference_amount_mismatch")
            db.commit()
            return True
        event.processing_status = "reconciled"
        event.normalized_data = {
            **_safe_event_data(webhook_data),
            "ledger_transaction_id": existing_transaction.id,
        }
        db.commit()
        return True

    clearing = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == salary_account.user_id,
        LedgerAccount.account_type == "provider_clearing",
        LedgerAccount.reference_id == "paystack",
        LedgerAccount.currency == "NGN",
    ))
    if clearing is None:
        clearing = LedgerAccount(
            user_id=salary_account.user_id,
            account_type="provider_clearing",
            reference_id="paystack",
            currency="NGN",
        )
        db.add(clearing)
        db.flush()

    try:
        transaction = post_ledger_transaction(
            db,
            user_id=salary_account.user_id,
            transaction_type="salary_payin",
            idempotency_key=f"paystack:charge:{reference}",
            external_reference=reference,
            entries=[
                EntryInput(clearing.id, "debit", event.amount_kobo),
                EntryInput(salary_ledger.id, "credit", event.amount_kobo),
            ],
            commit=False,
        )
    except LedgerValidationError as error:
        raise PaystackReconciliationError(str(error)) from error

    event.processing_status = "reconciled"
    event.normalized_data = {
        **_safe_event_data(webhook_data),
        "ledger_transaction_id": transaction.id,
    }
    db.add(Notification(
        user_id=salary_account.user_id,
        notification_type="salary.received",
        title="Salary payment received",
        message=f"NGN {event.amount_kobo / 100:,.2f} was confirmed in your salary account.",
        data={"transaction_id": transaction.id, "amount_kobo": event.amount_kobo},
    ))
    record_audit_event(
        db,
        user_id=salary_account.user_id,
        action="salary_payin.reconciled",
        entity_type="ledger_transaction",
        entity_id=transaction.id,
        details={"provider": "paystack", "amount_kobo": event.amount_kobo},
    )
    db.commit()
    return True


def reconcile_paystack_event(db: Session, event_id: str) -> bool:
    """Process one queued event. Returns false when waiting on account assignment."""
    event = db.scalar(select(ProviderWebhookEvent).where(
        ProviderWebhookEvent.id == event_id,
        ProviderWebhookEvent.provider == "paystack",
    ).with_for_update())
    if event is None or event.processing_status not in {
        "awaiting_reconciliation",
        "awaiting_account_mapping",
    }:
        return True
    if event.event_type in {
        "dedicatedaccount.assign.success",
        "dedicatedaccount.assign.failed",
    }:
        return _process_assignment(db, event)
    if event.event_type == "charge.success":
        return _process_charge(db, event)
    if event.event_type in {"transfer.success", "transfer.failed", "transfer.reversed"}:
        payout = db.scalar(select(BeneficiaryPayout).where(
            BeneficiaryPayout.provider_reference == event.external_reference,
        ))
        if payout is None:
            event.processing_status = "awaiting_account_mapping"
            event.next_attempt_at = utc_now() + timedelta(seconds=60)
            db.commit()
            return False
        if event.amount_kobo != payout.amount_kobo or event.currency != "NGN":
            _reject(event, "transfer_event_amount_or_currency_mismatch")
            db.commit()
            return True
        payout_status = process_beneficiary_payout(
            db, payout.id, allow_initiate=False, force_verify=True
        )
        if payout_status == "verification_pending":
            event.next_attempt_at = utc_now() + timedelta(seconds=60)
            db.commit()
            return False
        event.processing_status = "reconciled"
        db.commit()
        return True
    event.processing_status = "recorded_unhandled"
    db.commit()
    return True
