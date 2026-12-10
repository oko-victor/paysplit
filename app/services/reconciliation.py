"""Reconciliation of provider webhook events into ledger salary credits.

A verified Paystack ``charge.success`` event is matched to a previously
created PaymentIntent by reference. A match credits the user's salary
collection ledger account (offset by the provider clearing account) exactly
once, using the ledger's own idempotency key. When the user has auto-split
enabled, the confirmed salary credit immediately previews and executes the
user's active split rules, so the split happens automatically every pay
cycle without a client call.
"""
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    LedgerAccount,
    LedgerTransaction,
    PaymentIntent,
    ProviderWebhookEvent,
    SalaryAccount,
    UserProfile,
)
from app.services.ledger import EntryInput, LedgerValidationError, post_ledger_transaction
from app.services.split_execution import SplitExecutionError, execute_internal_wallet_allocations
from app.services.split_runs import SplitRunError, create_split_preview

logger = logging.getLogger(__name__)

PROVIDER_CLEARING_REFERENCE = "paystack"

STATUS_UNMATCHED = "unmatched_reference"
STATUS_AMOUNT_MISMATCH = "amount_mismatch"
STATUS_RECONCILED = "reconciled_salary_credit"
STATUS_SPLIT_FAILED = "reconciled_credit_split_failed"


class ReconciliationError(ValueError):
    pass


def _clearing_ledger_account(db: Session, user_id: str) -> LedgerAccount:
    account = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == user_id,
        LedgerAccount.account_type == "provider_clearing",
        LedgerAccount.reference_id == PROVIDER_CLEARING_REFERENCE,
        LedgerAccount.currency == "NGN",
    ))
    if account is None:
        account = LedgerAccount(
            user_id=user_id,
            account_type="provider_clearing",
            reference_id=PROVIDER_CLEARING_REFERENCE,
            currency="NGN",
        )
        db.add(account)
        db.flush()
    return account


def _run_auto_split(db: Session, profile: UserProfile, salary_transaction_id: str) -> None:
    """Preview and execute the user's rules against a confirmed salary credit."""
    plan = create_split_preview(db, user_id=profile.id, salary_transaction_id=salary_transaction_id)
    execute_internal_wallet_allocations(
        db, user_id=profile.id, run_id=plan.run.id
    )


def reconcile_event(db: Session, event: ProviderWebhookEvent) -> ProviderWebhookEvent:
    """Reconcile one stored webhook event. Safe to call more than once."""
    if event.event_type != "charge.success":
        return event
    if event.processing_status != "awaiting_reconciliation":
        return event
    if not event.external_reference or event.amount_kobo is None:
        event.processing_status = STATUS_UNMATCHED
        db.commit()
        return event

    intent = db.scalar(select(PaymentIntent).where(
        PaymentIntent.reference == event.external_reference
    ))
    if intent is None:
        event.processing_status = STATUS_UNMATCHED
        db.commit()
        return event

    if intent.status == "confirmed":
        # The credit was already posted for this deposit; never post twice.
        event.processing_status = STATUS_RECONCILED
        db.commit()
        return event

    if intent.amount_kobo != event.amount_kobo:
        event.processing_status = STATUS_AMOUNT_MISMATCH
        db.commit()
        return event

    profile = db.get(UserProfile, intent.user_id)
    salary = db.scalar(select(SalaryAccount).where(
        SalaryAccount.user_id == intent.user_id, SalaryAccount.status == "active"
    ))
    if profile is None or salary is None:
        raise ReconciliationError(
            "Payment intent has no user profile or active salary account"
        )

    salary_ledger = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == profile.id,
        LedgerAccount.account_type == "salary_collection",
        LedgerAccount.reference_id == salary.id,
        LedgerAccount.currency == "NGN",
    ))
    if salary_ledger is None:
        raise ReconciliationError("Salary collection ledger account is not provisioned")
    clearing = _clearing_ledger_account(db, profile.id)

    try:
        transaction = post_ledger_transaction(
            db,
            user_id=profile.id,
            transaction_type="salary_payin",
            idempotency_key=f"salary:payin:{event.provider}:{event.event_key}"[:120],
            entries=[
                EntryInput(clearing.id, "debit", event.amount_kobo),
                EntryInput(salary_ledger.id, "credit", event.amount_kobo),
            ],
            commit=False,
        )
    except LedgerValidationError as error:
        raise ReconciliationError(str(error)) from error
    transaction.external_reference = intent.reference

    intent.status = "confirmed"
    intent.confirmed_at = transaction.created_at
    event.processing_status = STATUS_RECONCILED
    db.commit()

    if profile.auto_split_enabled and profile.email_verified and profile.kyc_status == "approved":
        try:
            _run_auto_split(db, profile, transaction.id)
        except (SplitRunError, SplitExecutionError, ReconciliationError) as error:
            # The salary credit stands; only the automatic split failed.
            db.rollback()
            event.processing_status = STATUS_SPLIT_FAILED
            db.commit()
            logger.warning("Auto-split failed for event %s: %s", event.id, error)
    return event


def reconcile_pending_events(db: Session, *, limit: int = 50) -> list[ProviderWebhookEvent]:
    """Reconcile every stored event still awaiting reconciliation. Scheduler-safe."""
    events = db.scalars(
        select(ProviderWebhookEvent)
        .where(
            ProviderWebhookEvent.event_type == "charge.success",
            ProviderWebhookEvent.processing_status == "awaiting_reconciliation",
        )
        .order_by(ProviderWebhookEvent.received_at)
        .limit(limit)
    ).all()
    reconciled = []
    for event in events:
        try:
            reconcile_event(db, event)
        except (ReconciliationError, LedgerValidationError) as error:
            db.rollback()
            logger.warning("Could not reconcile event %s: %s", event.id, error)
            continue
        reconciled.append(event)
    return reconciled
