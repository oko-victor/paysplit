from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Beneficiary, BeneficiaryPayout, LedgerAccount, LedgerEntry, Notification,
    SplitRun, SplitRunItem, Wallet, SalaryAccount,
)
from app.services.ledger import EntryInput, LedgerValidationError, post_ledger_transaction
from app.services.audit import record_audit_event


class SplitExecutionError(ValueError):
    pass


def _account_balance(db: Session, account_id: str) -> int:
    totals = db.execute(
        select(LedgerEntry.direction, func.coalesce(func.sum(LedgerEntry.amount_kobo), 0))
        .where(LedgerEntry.account_id == account_id, LedgerEntry.currency == "NGN")
        .group_by(LedgerEntry.direction)
    ).all()
    credits = sum(int(total or 0) for direction, total in totals if direction == "credit")
    debits = sum(int(total or 0) for direction, total in totals if direction == "debit")
    return credits - debits


def execute_internal_wallet_allocations(db: Session, *, user_id: str, run_id: str) -> SplitRun:
    """Post wallet allocations and reserve beneficiary transfers exactly once."""
    run = db.scalar(select(SplitRun).where(
        SplitRun.id == run_id, SplitRun.user_id == user_id
    ).with_for_update())
    if run is None:
        raise SplitExecutionError("Split run not found")

    items = db.scalars(
        select(SplitRunItem).where(SplitRunItem.split_run_id == run.id)
        .order_by(SplitRunItem.priority, SplitRunItem.created_at)
    ).all()

    if run.status in {"successful", "partially_completed", "pending_external_transfer"}:
        # A previously executed run is safe to fetch again; never start another allocation.
        return run
    if run.status != "planned":
        raise SplitExecutionError("Only a planned split run can be executed")

    salary = db.scalar(select(SalaryAccount).where(
        SalaryAccount.user_id == user_id, SalaryAccount.status == "active"
    ))
    if salary is None:
        raise SplitExecutionError("An active salary account is required")
    # Lock the source account row on databases that support row-level locks so
    # concurrent split runs cannot both spend the same available balance.
    salary_ledger = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == user_id,
        LedgerAccount.account_type == "salary_collection",
        LedgerAccount.reference_id == salary.id,
        LedgerAccount.currency == "NGN",
    ).with_for_update())
    if salary_ledger is None:
        raise SplitExecutionError("Salary collection ledger account is not provisioned")

    wallet_successes = 0
    skipped = 0
    external_pending = 0
    # Only execute the amount approved by this preview. A later deposit into
    # the same salary account must not enlarge this run's spending authority.
    remaining_planned_allocation = max(int(run.allocated_kobo), 0)

    for item in items:
        if item.status == "skipped_insufficient_funds":
            skipped += 1
            continue
        if item.status not in {"ready", "pending_external_transfer"}:
            if item.status == "successful":
                wallet_successes += 1
            continue

        if item.destination_type == "beneficiary":
            beneficiary = db.scalar(select(Beneficiary).where(
                Beneficiary.id == item.destination_id,
                Beneficiary.user_id == user_id,
            ).with_for_update())
            if beneficiary is None:
                raise SplitExecutionError("A beneficiary destination no longer exists")
            available = min(
                max(_account_balance(db, salary_ledger.id), 0),
                remaining_planned_allocation,
            )
            if item.requested_kobo > available:
                item.available_kobo = max(available, 0)
                item.status = "skipped_insufficient_funds"
                skipped += 1
                db.flush()
                continue

            payout_holding = db.scalar(select(LedgerAccount).where(
                LedgerAccount.user_id == user_id,
                LedgerAccount.account_type == "beneficiary_payout_holding",
                LedgerAccount.reference_id == item.id,
                LedgerAccount.currency == "NGN",
            ))
            if payout_holding is None:
                payout_holding = LedgerAccount(
                    user_id=user_id,
                    account_type="beneficiary_payout_holding",
                    reference_id=item.id,
                    currency="NGN",
                )
                db.add(payout_holding)
                db.flush()

            payout = db.scalar(select(BeneficiaryPayout).where(
                BeneficiaryPayout.split_run_item_id == item.id
            ))
            if payout is None:
                payout = BeneficiaryPayout(
                    user_id=user_id,
                    split_run_item_id=item.id,
                    beneficiary_id=beneficiary.id,
                    amount_kobo=item.requested_kobo,
                    provider_reference=f"paysplit-{item.id}"[:120],
                    status="pending",
                )
                db.add(payout)
            try:
                post_ledger_transaction(
                    db,
                    user_id=user_id,
                    transaction_type="beneficiary_payout_reserved",
                    idempotency_key=f"split:{run.id}:beneficiary:{item.id}:reserve",
                    entries=[
                        EntryInput(salary_ledger.id, "debit", item.requested_kobo),
                        EntryInput(payout_holding.id, "credit", item.requested_kobo),
                    ],
                    commit=False,
                )
            except LedgerValidationError as error:
                raise SplitExecutionError(str(error)) from error
            item.status = "payout_queued"
            item.available_kobo = available
            remaining_planned_allocation -= item.requested_kobo
            external_pending += 1
            db.flush()
            continue

        wallet = db.scalar(select(Wallet).where(
            Wallet.id == item.destination_id, Wallet.user_id == user_id
        ).with_for_update())
        if wallet is None:
            raise SplitExecutionError("A wallet destination no longer exists")

        wallet_ledger = db.scalar(select(LedgerAccount).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type == "wallet",
            LedgerAccount.reference_id == wallet.id,
            LedgerAccount.currency == "NGN",
        ))
        if wallet_ledger is None:
            wallet_ledger = LedgerAccount(
                user_id=user_id, account_type="wallet",
                reference_id=wallet.id, currency="NGN",
            )
            db.add(wallet_ledger)
            db.flush()

        available = min(
            max(_account_balance(db, salary_ledger.id), 0),
            remaining_planned_allocation,
        )
        if item.requested_kobo > available:
            item.available_kobo = max(available, 0)
            item.status = "skipped_insufficient_funds"
            skipped += 1
            db.flush()
            continue

        try:
            post_ledger_transaction(
                db,
                user_id=user_id,
                transaction_type="wallet_allocation",
                idempotency_key=f"split:{run.id}:rule:{item.rule_id}",
                entries=[
                    EntryInput(salary_ledger.id, "debit", item.requested_kobo),
                    EntryInput(wallet_ledger.id, "credit", item.requested_kobo),
                ],
                commit=False,
            )
        except LedgerValidationError as error:
            raise SplitExecutionError(str(error)) from error
        item.status = "successful"
        item.available_kobo = available
        wallet_successes += 1
        remaining_planned_allocation -= item.requested_kobo
        db.flush()

    current_balance = max(_account_balance(db, salary_ledger.id), 0)
    run.allocated_kobo = sum(
        item.requested_kobo
        for item in items
        if item.status in {
            "successful", "payout_queued", "payout_initiated", "payout_successful"
        }
    )
    run.remaining_kobo = current_balance
    if external_pending and not wallet_successes:
        run.status = "pending_external_transfer"
    elif wallet_successes and (external_pending or skipped):
        run.status = "partially_completed"
    elif wallet_successes:
        run.status = "successful"
    elif skipped:
        run.status = "failed"
    else:
        run.status = "successful"
    notification_details = {
        "split_run_id": run.id,
        "allocated_kobo": run.allocated_kobo,
        "remaining_kobo": run.remaining_kobo,
    }
    if run.status == "successful":
        notification_type = "split.completed"
        title = "Split completed"
        message = (
            f"Your split completed. NGN {run.allocated_kobo / 100:,.2f} "
            "was allocated to internal wallets."
        )
    elif run.status == "partially_completed":
        notification_type = "split.partially_completed"
        title = "Split partially completed"
        message = (
            f"NGN {run.allocated_kobo / 100:,.2f} was allocated to internal wallets. "
            "Some rules were skipped or are awaiting external provider processing."
        )
    elif run.status == "pending_external_transfer":
        notification_type = "split.pending_external_transfer"
        title = "Split awaiting bank transfer"
        message = (
            "Your split plan includes beneficiary transfers queued for provider processing."
        )
    else:
        notification_type = "split.failed"
        title = "Split could not be completed"
        message = "No internal wallet allocations were completed. Review your split run."
    db.add(Notification(
        user_id=user_id,
        notification_type=notification_type,
        title=title,
        message=message,
        data=notification_details,
    ))

    record_audit_event(
        db,
        user_id=user_id,
        action="split_run.executed",
        entity_type="split_run",
        entity_id=run.id,
        details={
            "wallet_allocations": wallet_successes,
            "skipped_rules": skipped,
            "pending_beneficiary_transfers": external_pending,
        },
    )
    db.commit()
    db.refresh(run)
    return run
