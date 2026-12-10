"""Idempotent test-mode Paystack payouts for beneficiary split rules."""
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Beneficiary,
    BeneficiaryPayout,
    LedgerAccount,
    LedgerEntry,
    Notification,
    SalaryAccount,
    SplitRun,
    SplitRunItem,
    UserProfile,
)
from app.providers.paystack import PaystackProviderError, paystack
from app.services.audit import record_audit_event
from app.services.ledger import EntryInput, LedgerValidationError, post_ledger_transaction


class PaystackPayoutError(RuntimeError):
    pass


def _normalized_name(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def _settle_source_balance(db: Session, account_id: str) -> int:
    totals = db.execute(
        select(LedgerEntry.direction, func.coalesce(func.sum(LedgerEntry.amount_kobo), 0))
        .where(LedgerEntry.account_id == account_id, LedgerEntry.currency == "NGN")
        .group_by(LedgerEntry.direction)
    ).all()
    credits = sum(int(total or 0) for direction, total in totals if direction == "credit")
    debits = sum(int(total or 0) for direction, total in totals if direction == "debit")
    return credits - debits


def _finish_payout(
    db: Session,
    payout: BeneficiaryPayout,
    item: SplitRunItem,
    run: SplitRun,
    *,
    provider_status: str,
    failure_reason: str | None = None,
) -> None:
    user_id = payout.user_id
    previous_status = payout.status
    holding = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == user_id,
        LedgerAccount.account_type == "beneficiary_payout_holding",
        LedgerAccount.reference_id == item.id,
        LedgerAccount.currency == "NGN",
    ).with_for_update())
    salary = db.scalar(select(SalaryAccount).where(
        SalaryAccount.user_id == user_id,
    ))
    salary_ledger = db.scalar(select(LedgerAccount).where(
        LedgerAccount.user_id == user_id,
        LedgerAccount.account_type == "salary_collection",
        LedgerAccount.reference_id == salary.id if salary else "",
        LedgerAccount.currency == "NGN",
    ).with_for_update())
    if holding is None or salary_ledger is None:
        raise PaystackPayoutError("Payout ledger accounts are not available")
    if provider_status == "success" and previous_status == "successful":
        return

    if provider_status == "success" and previous_status != "successful":
        if _settle_source_balance(db, holding.id) < payout.amount_kobo:
            raise PaystackPayoutError("Payout reservation is missing from the holding account")
        clearing = db.scalar(select(LedgerAccount).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type == "provider_clearing",
            LedgerAccount.reference_id == "paystack",
            LedgerAccount.currency == "NGN",
        ))
        if clearing is None:
            clearing = LedgerAccount(
                user_id=user_id,
                account_type="provider_clearing",
                reference_id="paystack",
                currency="NGN",
            )
            db.add(clearing)
            db.flush()
        post_ledger_transaction(
            db,
            user_id=user_id,
            transaction_type="beneficiary_payout_settled",
            idempotency_key=f"payout:{payout.id}:settled",
            external_reference=f"{payout.provider_reference}:settled",
            entries=[
                EntryInput(holding.id, "debit", payout.amount_kobo),
                EntryInput(clearing.id, "credit", payout.amount_kobo),
            ],
            commit=False,
        )
        payout.status = "successful"
        item.status = "payout_successful"
        notification_type = "beneficiary_payout.success"
        title = "Bank transfer completed"
        message = f"NGN {payout.amount_kobo / 100:,.2f} was sent to your beneficiary."
        action = "beneficiary_payout.succeeded"
    elif provider_status != "success" and previous_status == "successful":
        clearing = db.scalar(select(LedgerAccount).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type == "provider_clearing",
            LedgerAccount.reference_id == "paystack",
            LedgerAccount.currency == "NGN",
        ).with_for_update())
        # This clearing account also records inbound salary entries, so its
        # net balance is not an availability check for one settled payout.
        if clearing is None:
            raise PaystackPayoutError("Provider clearing ledger account is not available")
        post_ledger_transaction(
            db,
            user_id=user_id,
            transaction_type="beneficiary_payout_reversed",
            idempotency_key=f"payout:{payout.id}:provider-reversal",
            external_reference=f"{payout.provider_reference}:provider-reversal",
            entries=[
                EntryInput(clearing.id, "debit", payout.amount_kobo),
                EntryInput(salary_ledger.id, "credit", payout.amount_kobo),
            ],
            commit=False,
        )
        payout.status = "reversed"
        payout.failure_reason = (failure_reason or provider_status)[:160]
        item.status = "payout_reversed"
        notification_type = "beneficiary_payout.reversed"
        title = "Bank transfer was reversed"
        message = f"NGN {payout.amount_kobo / 100:,.2f} was returned to your salary balance."
        action = "beneficiary_payout.reversed"
    elif provider_status != "success":
        if _settle_source_balance(db, holding.id) < payout.amount_kobo:
            raise PaystackPayoutError("Payout reservation is missing from the holding account")
        post_ledger_transaction(
            db,
            user_id=user_id,
            transaction_type="beneficiary_payout_reversed",
            idempotency_key=f"payout:{payout.id}:reversed",
            external_reference=f"{payout.provider_reference}:reversed",
            entries=[
                EntryInput(holding.id, "debit", payout.amount_kobo),
                EntryInput(salary_ledger.id, "credit", payout.amount_kobo),
            ],
            commit=False,
        )
        is_reversed = provider_status == "reversed"
        payout.status = "reversed" if is_reversed else "failed"
        payout.failure_reason = (failure_reason or provider_status)[:160]
        if is_reversed:
            item.status = "payout_reversed"
            notification_type = "beneficiary_payout.reversed"
            title = "Bank transfer was reversed"
            message = f"NGN {payout.amount_kobo / 100:,.2f} was returned to your salary balance."
            action = "beneficiary_payout.reversed"
        else:
            item.status = "payout_failed"
            notification_type = "beneficiary_payout.failed"
            title = "Bank transfer was not completed"
            message = (
                f"NGN {payout.amount_kobo / 100:,.2f} was returned to your salary balance. "
                "Review the beneficiary details before the next pay cycle."
            )
            action = "beneficiary_payout.failed"

    db.add(Notification(
        user_id=user_id,
        notification_type=notification_type,
        title=title,
        message=message,
        data={
            "split_run_id": run.id,
            "payout_id": payout.id,
            "amount_kobo": payout.amount_kobo,
        },
    ))
    record_audit_event(
        db,
        user_id=user_id,
        action=action,
        entity_type="beneficiary_payout",
        entity_id=payout.id,
        details={"provider": "paystack", "amount_kobo": payout.amount_kobo},
    )

    items = db.scalars(select(SplitRunItem).where(
        SplitRunItem.split_run_id == run.id
    )).all()
    pending = any(item.status in {"payout_queued", "payout_initiated"} for item in items)
    skipped = any(item.status in {"skipped_insufficient_funds", "payout_failed", "payout_reversed"} for item in items)
    successful = any(
        item.status in {"successful", "payout_successful"} for item in items
    )
    if pending and successful or (successful and skipped):
        run.status = "partially_completed"
    elif pending:
        run.status = "pending_external_transfer"
    elif successful:
        run.status = "successful"
    else:
        run.status = "failed"
    run.allocated_kobo = sum(
        item.requested_kobo
        for item in items
        if item.status in {
            "successful", "payout_queued", "payout_initiated", "payout_successful"
        }
    )
    run.remaining_kobo = max(_settle_source_balance(db, salary_ledger.id), 0)
    db.commit()


def process_beneficiary_payout(
    db: Session, payout_id: str, *, allow_initiate: bool = True, force_verify: bool = False
) -> str:
    payout = db.scalar(select(BeneficiaryPayout).where(
        BeneficiaryPayout.id == payout_id
    ).with_for_update())
    if payout is None or (payout.status in {"successful", "failed", "reversed"} and not force_verify):
        return payout.status if payout else "missing"

    item = db.scalar(select(SplitRunItem).where(
        SplitRunItem.id == payout.split_run_item_id
    ).with_for_update())
    run = db.scalar(select(SplitRun).where(SplitRun.id == item.split_run_id)) if item else None
    beneficiary = db.scalar(select(Beneficiary).where(
        Beneficiary.id == payout.beneficiary_id,
        Beneficiary.user_id == payout.user_id,
    ))
    profile = db.get(UserProfile, payout.user_id)
    if item is None or run is None or profile is None or (
        beneficiary is None and not (force_verify and payout.status == "successful")
    ):
        raise PaystackPayoutError("Payout destination is not available")

    if payout.status in {"failed", "reversed"}:
        return payout.status

    try:
        transfer = paystack.verify_transfer(payout.provider_reference)
        if transfer is None:
            if payout.status == "successful":
                # A delayed or temporarily missing lookup cannot undo a settled payout.
                return "verification_pending"
            if not allow_initiate or force_verify:
                payout.status = "transfer_initiated"
                item.status = "payout_initiated"
                db.commit()
                return payout.status
            already_initiated = payout.status == "transfer_initiated"
            if not already_initiated and (
                not profile.email_verified or profile.kyc_status != "approved"
            ):
                _finish_payout(
                    db,
                    payout,
                    item,
                    run,
                    provider_status="failed",
                    failure_reason="account_eligibility_changed",
                )
                return payout.status
            recipient_code = (
                payout.provider_recipient_code or beneficiary.paystack_recipient_code
            )
            if not recipient_code:
                resolution = paystack.resolve_bank_account(
                    account_number=beneficiary.account_number,
                    bank_code=beneficiary.bank_code,
                )
                resolved_name = resolution.get("account_name")
                if not isinstance(resolved_name, str) or not resolved_name.strip():
                    raise PaystackProviderError("Paystack bank account lookup was incomplete")
                if beneficiary.account_name and (
                    _normalized_name(beneficiary.account_name)
                    != _normalized_name(resolved_name)
                ):
                    _finish_payout(
                        db,
                        payout,
                        item,
                        run,
                        provider_status="failed",
                        failure_reason="beneficiary_account_name_mismatch",
                    )
                    return payout.status
                beneficiary.account_name = resolved_name[:160]
                recipient = paystack.create_transfer_recipient(
                    name=resolved_name,
                    account_number=beneficiary.account_number,
                    bank_code=beneficiary.bank_code,
                )
                recipient_code = recipient.get("recipient_code")
                if not isinstance(recipient_code, str) or not recipient_code:
                    raise PaystackProviderError("Paystack recipient response was incomplete")
                beneficiary.paystack_recipient_code = recipient_code
            payout.provider_recipient_code = recipient_code
            db.commit()

            # Record the external attempt before issuing the request. On an
            # ambiguous result, retries verify first and reuse the same
            # recipient and reference so Paystack can deduplicate the transfer.
            payout.status = "transfer_initiated"
            item.status = "payout_initiated"
            db.commit()

            try:
                initiated = paystack.initiate_transfer(
                    amount_kobo=payout.amount_kobo,
                    recipient_code=recipient_code,
                    reference=payout.provider_reference,
                    reason=beneficiary.narration or f"PaySplit {beneficiary.name}",
                )
            except PaystackProviderError as error:
                if error.retryable:
                    raise
                _finish_payout(
                    db, payout, item, run, provider_status="failed", failure_reason="provider_rejected_transfer"
                )
                return payout.status
            transfer_code = initiated.get("transfer_code")
            payout.provider_transfer_code = (
                str(transfer_code)[:120] if transfer_code is not None else None
            )
            db.commit()
            transfer = paystack.verify_transfer(payout.provider_reference)
            if transfer is None:
                return payout.status

        if (
            transfer.get("domain") != "test"
            or transfer.get("reference") != payout.provider_reference
            or transfer.get("currency") != "NGN"
            or transfer.get("amount") != payout.amount_kobo
        ):
            _finish_payout(
                db, payout, item, run, provider_status="failed", failure_reason="verified_transfer_mismatch"
            )
            return payout.status

        transfer_recipient = transfer.get("recipient")
        if isinstance(transfer_recipient, dict):
            transfer_recipient = transfer_recipient.get("recipient_code")
        expected_recipient_code = payout.provider_recipient_code
        if expected_recipient_code is None and beneficiary is not None:
            expected_recipient_code = beneficiary.paystack_recipient_code
        if expected_recipient_code and transfer_recipient != expected_recipient_code:
            _finish_payout(
                db, payout, item, run, provider_status="failed", failure_reason="verified_recipient_mismatch"
            )
            return payout.status

        status = transfer.get("status")
        transfer_code = transfer.get("transfer_code")
        if transfer_code:
            payout.provider_transfer_code = str(transfer_code)[:120]
        if status in {"success", "failed", "reversed"}:
            _finish_payout(
                db,
                payout,
                item,
                run,
                provider_status=status,
                failure_reason=transfer.get("reason") if status != "success" else None,
            )
            return payout.status

        payout.status = "transfer_initiated"
        item.status = "payout_initiated"
        db.commit()
        return payout.status
    except PaystackProviderError as error:
        if error.retryable:
            raise PaystackPayoutError(str(error)) from error
        _finish_payout(
            db,
            payout,
            item,
            run,
            provider_status="failed",
            failure_reason="provider_rejected_transfer",
        )
        return payout.status
    except LedgerValidationError as error:
        raise PaystackPayoutError("Payout ledger settlement failed") from error
