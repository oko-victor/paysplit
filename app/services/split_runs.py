from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Beneficiary, LedgerAccount, LedgerEntry, LedgerTransaction, SalaryAccount,
    SplitRuleRecord, SplitRun, SplitRunItem, Wallet, new_id,
)
from app.services.split_engine import SplitRule, calculate_split
from app.services.audit import record_audit_event


class SplitRunError(ValueError):
    pass


@dataclass(frozen=True)
class SplitRunPlan:
    run: SplitRun
    items: tuple[SplitRunItem, ...]


def create_split_preview(db: Session, *, user_id: str, salary_transaction_id: str) -> SplitRunPlan:
    """Persist an idempotent allocation preview for a reconciled salary pay-in.

    This deliberately does not move money or initiate external transfers.
    """
    source = db.scalar(
        select(LedgerTransaction).where(
            LedgerTransaction.id == salary_transaction_id,
            LedgerTransaction.user_id == user_id,
            LedgerTransaction.transaction_type == "salary_payin",
            LedgerTransaction.status == "successful",
        )
    )
    if source is None:
        raise SplitRunError("A successful, reconciled salary pay-in is required")

    existing = db.scalar(
        select(SplitRun).where(SplitRun.idempotency_key == f"preview:{source.id}")
    )
    if existing is not None:
        items = db.scalars(
            select(SplitRunItem).where(SplitRunItem.split_run_id == existing.id)
            .order_by(SplitRunItem.priority, SplitRunItem.created_at)
        ).all()
        return SplitRunPlan(existing, tuple(items))

    salary_account = db.scalar(
        select(SalaryAccount).where(
            SalaryAccount.user_id == user_id,
            SalaryAccount.status == "active",
        )
    )
    if salary_account is None:
        raise SplitRunError("An active salary account is required")

    ledger_salary_account = db.scalar(
        select(LedgerAccount).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type == "salary_collection",
            LedgerAccount.reference_id == salary_account.id,
            LedgerAccount.currency == "NGN",
        )
    )
    if ledger_salary_account is None:
        raise SplitRunError("The salary collection ledger account is not provisioned")

    salary_credit = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
            LedgerEntry.transaction_id == source.id,
            LedgerEntry.account_id == ledger_salary_account.id,
            LedgerEntry.direction == "credit",
            LedgerEntry.currency == "NGN",
        )
    )
    if not salary_credit or salary_credit <= 0:
        raise SplitRunError("The salary pay-in has no confirmed credit to the salary account")

    balance_rows = db.execute(
        select(LedgerEntry.direction, func.sum(LedgerEntry.amount_kobo))
        .where(LedgerEntry.account_id == ledger_salary_account.id, LedgerEntry.currency == "NGN")
        .group_by(LedgerEntry.direction)
    ).all()
    credits = sum(int(total or 0) for direction, total in balance_rows if direction == "credit")
    debits = sum(int(total or 0) for direction, total in balance_rows if direction == "debit")
    available_balance = credits - debits
    # A user may already have used part of this salary. Never preview more
    # than the lesser of the original pay-in and the current ledger balance.
    available_for_this_salary = min(max(available_balance, 0), int(salary_credit))

    records = db.scalars(
        select(SplitRuleRecord).where(
            SplitRuleRecord.user_id == user_id,
            SplitRuleRecord.is_active.is_(True),
        ).order_by(SplitRuleRecord.priority, SplitRuleRecord.created_at)
    ).all()
    if not records:
        raise SplitRunError("At least one active split rule is required")

    rules = []
    for order, record in enumerate(records):
        destination_model = Wallet if record.destination_type == "wallet" else Beneficiary
        destination = db.scalar(
            select(destination_model).where(
                destination_model.id == record.destination_id,
                destination_model.user_id == user_id,
            ).with_for_update()
        )
        if destination is None:
            raise SplitRunError(f"Rule {record.id} has a missing destination")
        value = record.fixed_amount_kobo if record.method == "fixed" else record.percentage
        rules.append(SplitRule(
            id=record.id,
            name=destination.name,
            destination_type=record.destination_type,
            destination_id=record.destination_id,
            method=record.method,
            value=value,
            priority=record.priority,
            created_order=order,
        ))

    try:
        result = calculate_split(
            int(salary_credit), rules, available_kobo=available_for_this_salary
        )
    except ValueError as error:
        raise SplitRunError(f"Split rules could not be evaluated: {error}") from error
    run = SplitRun(
        user_id=user_id,
        salary_transaction_id=source.id,
        idempotency_key=f"preview:{source.id}",
        salary_amount_kobo=salary_credit,
        allocated_kobo=result.allocated_kobo,
        remaining_kobo=result.remaining_kobo,
        status="planned",
    )
    db.add(run)
    db.flush()

    items = [
        SplitRunItem(
            split_run_id=run.id,
            rule_id=allocation.rule_id,
            destination_type=allocation.destination_type,
            destination_id=allocation.destination_id,
            priority=allocation.priority,
            requested_kobo=allocation.requested_kobo,
            available_kobo=allocation.available_kobo,
            status=allocation.status.value,
        )
        for allocation in result.allocations
    ]
    db.add_all(items)
    record_audit_event(
        db,
        user_id=user_id,
        action="split_run.previewed",
        entity_type="split_run",
        entity_id=run.id,
        details={"rule_count": len(items), "salary_transaction_id": source.id},
    )
    db.commit()
    db.refresh(run)
    return SplitRunPlan(run, tuple(items))
