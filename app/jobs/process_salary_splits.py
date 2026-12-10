"""Process newly reconciled salary pay-ins and retry planned split runs.

Run one process per database. Invoke as a long-running worker or with ``--once``
from a platform scheduler. Only successful salary_payin ledger transactions
can create an automatic run; provider webhooks alone are not sufficient.
"""
import argparse
import logging
import signal
import time
from dataclasses import dataclass

from sqlalchemy import case, exists, select
from sqlalchemy.exc import SQLAlchemyError

from app.db import SessionLocal
from app.core.encryption import require_field_encryption_key
from app.models import (
    BeneficiaryPayout,
    LedgerTransaction,
    ProviderWebhookEvent,
    SalaryAccount,
    SplitRuleRecord,
    SplitRun,
    UserProfile,
)
from app.jobs.retry_policy import next_retry_time, retry_is_due
from app.services.split_execution import (
    SplitExecutionError,
    execute_internal_wallet_allocations,
)
from app.services.split_runs import SplitRunError, create_split_preview
from app.services.paystack_reconciliation import (
    PaystackReconciliationError,
    reconcile_paystack_event,
)
from app.services.paystack_payouts import (
    PaystackPayoutError,
    process_beneficiary_payout,
)

logger = logging.getLogger("paysplit.salary_split_worker")
_stop_requested = False


@dataclass(frozen=True)
class BatchResult:
    discovered: int = 0
    executed: int = 0
    reconciled: int = 0
    failed: int = 0


def _planned_run_ids(limit: int) -> list[str]:
    with SessionLocal() as db:
        return list(db.scalars(
            select(SplitRun.id)
            .join(UserProfile, UserProfile.id == SplitRun.user_id)
            .join(SalaryAccount, SalaryAccount.user_id == UserProfile.id)
            .where(SplitRun.status == "planned")
            .where(
                UserProfile.email_verified.is_(True),
                UserProfile.kyc_status == "approved",
                SalaryAccount.status == "active",
            )
            .order_by(SplitRun.created_at, SplitRun.id)
            .limit(limit)
        ).all())


def _pending_paystack_event_ids(limit: int) -> list[str]:
    assignment_first = case(
        (ProviderWebhookEvent.event_type.like("dedicatedaccount.assign.%"), 0),
        else_=1,
    )
    with SessionLocal() as db:
        return list(db.scalars(
            select(ProviderWebhookEvent.id)
            .where(
                ProviderWebhookEvent.provider == "paystack",
                ProviderWebhookEvent.processing_status.in_(
                    ["awaiting_reconciliation", "awaiting_account_mapping"]
                ),
                retry_is_due(ProviderWebhookEvent),
            )
            .order_by(assignment_first, ProviderWebhookEvent.received_at)
            .limit(limit)
        ).all())


def _pending_payout_ids(limit: int) -> list[str]:
    with SessionLocal() as db:
        return list(db.scalars(
            select(BeneficiaryPayout.id)
            .where(
                BeneficiaryPayout.status.in_(["pending", "transfer_initiated"]),
                retry_is_due(BeneficiaryPayout),
            )
            .order_by(BeneficiaryPayout.created_at, BeneficiaryPayout.id)
            .limit(limit)
        ).all())


def _unplanned_salary_transaction_ids(limit: int) -> list[str]:
    has_run = exists().where(SplitRun.salary_transaction_id == LedgerTransaction.id)
    has_active_rule = exists().where(
        SplitRuleRecord.user_id == LedgerTransaction.user_id,
        SplitRuleRecord.is_active.is_(True),
    )
    with SessionLocal() as db:
        return list(db.scalars(
            select(LedgerTransaction.id)
            .join(UserProfile, UserProfile.id == LedgerTransaction.user_id)
            .join(SalaryAccount, SalaryAccount.user_id == UserProfile.id)
            .where(
                LedgerTransaction.transaction_type == "salary_payin",
                LedgerTransaction.status == "successful",
                UserProfile.email_verified.is_(True),
                UserProfile.kyc_status == "approved",
                SalaryAccount.status == "active",
                has_active_rule,
                ~has_run,
            )
            .order_by(LedgerTransaction.created_at, LedgerTransaction.id)
            .limit(limit)
        ).all())


def _execute_run(run_id: str) -> None:
    with SessionLocal() as db:
        run = db.scalar(select(SplitRun).where(SplitRun.id == run_id))
        if run is None:
            return
        execute_internal_wallet_allocations(db, user_id=run.user_id, run_id=run.id)


def _preview_and_execute(transaction_id: str) -> None:
    with SessionLocal() as db:
        transaction = db.scalar(
            select(LedgerTransaction).where(LedgerTransaction.id == transaction_id)
        )
        if transaction is None:
            return
        plan = create_split_preview(
            db,
            user_id=transaction.user_id,
            salary_transaction_id=transaction.id,
        )
        execute_internal_wallet_allocations(
            db,
            user_id=transaction.user_id,
            run_id=plan.run.id,
        )


def _schedule_retry(model, item_id: str, error_code: str) -> None:
    """Persist a short error code and bounded retry time without error details."""
    with SessionLocal() as db:
        item = db.scalar(select(model).where(model.id == item_id).with_for_update())
        if item is None:
            return
        item.retry_count = min(item.retry_count + 1, 1_000_000)
        item.next_attempt_at = next_retry_time(item.retry_count)
        item.last_error_code = error_code
        db.commit()


def process_salary_split_batch(batch_size: int = 100) -> BatchResult:
    """Reconcile Paystack events and execute up to ``batch_size`` split work items."""
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be an integer from 1 to 1000")

    event_ids = _pending_paystack_event_ids(batch_size)
    reconciled = 0
    failed = 0
    for event_id in event_ids:
        if _stop_requested:
            break
        try:
            with SessionLocal() as db:
                completed = reconcile_paystack_event(db, event_id)
            reconciled += int(completed)
        except (PaystackReconciliationError, PaystackPayoutError):
            failed += 1
            logger.exception("Could not reconcile Paystack event %s", event_id)
            try:
                _schedule_retry(
                    ProviderWebhookEvent, event_id, "provider_reconciliation_retryable_error"
                )
            except SQLAlchemyError:
                logger.exception("Could not schedule retry for Paystack event %s", event_id)
        except SQLAlchemyError:
            failed += 1
            logger.exception("Database error while reconciling Paystack event %s", event_id)
            try:
                _schedule_retry(ProviderWebhookEvent, event_id, "reconciliation_database_error")
            except SQLAlchemyError:
                logger.exception("Could not schedule retry for Paystack event %s", event_id)

    planned_ids = _planned_run_ids(batch_size)
    remaining = batch_size - len(planned_ids)
    new_transaction_ids = (
        _unplanned_salary_transaction_ids(remaining) if remaining else []
    )
    discovered = len(planned_ids) + len(new_transaction_ids)
    executed = 0
    for run_id in planned_ids:
        if _stop_requested:
            break
        try:
            _execute_run(run_id)
            executed += 1
        except (SplitExecutionError, SQLAlchemyError):
            failed += 1
            logger.exception("Could not execute planned split run %s", run_id)

    for transaction_id in new_transaction_ids:
        if _stop_requested:
            break
        try:
            _preview_and_execute(transaction_id)
            executed += 1
        except (SplitRunError, SplitExecutionError, SQLAlchemyError):
            failed += 1
            logger.exception("Could not process salary pay-in %s", transaction_id)

    payout_ids = _pending_payout_ids(batch_size)
    for payout_id in payout_ids:
        if _stop_requested:
            break
        try:
            with SessionLocal() as db:
                process_beneficiary_payout(db, payout_id)
            executed += 1
        except PaystackPayoutError:
            failed += 1
            logger.exception("Could not process beneficiary payout %s", payout_id)
            try:
                _schedule_retry(BeneficiaryPayout, payout_id, "beneficiary_payout_retryable_error")
            except SQLAlchemyError:
                logger.exception("Could not schedule retry for payout %s", payout_id)
        except SQLAlchemyError:
            failed += 1
            logger.exception("Database error while processing beneficiary payout %s", payout_id)
            try:
                _schedule_retry(BeneficiaryPayout, payout_id, "beneficiary_payout_database_error")
            except SQLAlchemyError:
                logger.exception("Could not schedule retry for payout %s", payout_id)

    return BatchResult(
        discovered=discovered + len(event_ids) + len(payout_ids),
        executed=executed,
        reconciled=reconciled,
        failed=failed,
    )


def _handle_shutdown(signum, frame) -> None:
    del signum, frame
    global _stop_requested
    _stop_requested = True


def main() -> None:
    require_field_encryption_key()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="process one batch and exit")
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--batch-size", type=int, default=100)
    args = parser.parse_args()
    if args.interval_seconds < 1:
        parser.error("--interval-seconds must be positive")
    if not 1 <= args.batch_size <= 1000:
        parser.error("--batch-size must be from 1 to 1000")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _handle_shutdown)
    signal.signal(signal.SIGINT, _handle_shutdown)

    while not _stop_requested:
        try:
            result = process_salary_split_batch(args.batch_size)
            logger.info(
                "Paystack and salary batch finished: discovered=%d reconciled=%d executed=%d failed=%d",
                result.discovered,
                result.reconciled,
                result.executed,
                result.failed,
            )
        except SQLAlchemyError:
            logger.exception("Salary split batch could not query the database")
        if args.once or _stop_requested:
            break
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
