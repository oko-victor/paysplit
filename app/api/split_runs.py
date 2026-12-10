from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.db import get_db
from app.models import SplitRun, SplitRunItem, UserProfile
from app.services.split_runs import SplitRunError, create_split_preview
from app.services.split_execution import SplitExecutionError, execute_internal_wallet_allocations

router = APIRouter(prefix="/split-runs", tags=["split runs"])


def _serialize(run: SplitRun, items: list[SplitRunItem]) -> dict:
    return {
        "id": run.id,
        "salary_transaction_id": run.salary_transaction_id,
        "salary_amount_kobo": run.salary_amount_kobo,
        "allocated_kobo": run.allocated_kobo,
        "remaining_kobo": run.remaining_kobo,
        "status": run.status,
        "execution_status": "preview_only",
        "money_moved": False,
        "items": [
            {
                "rule_id": item.rule_id,
                "destination_type": item.destination_type,
                "destination_id": item.destination_id,
                "priority": item.priority,
                "requested_kobo": item.requested_kobo,
                "available_kobo": item.available_kobo,
                "status": item.status,
            }
            for item in items
        ],
    }


@router.post("/preview", status_code=201)
def preview_split(
    payload: dict,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    if not profile.email_verified or profile.kyc_status != "approved":
        raise HTTPException(status_code=403, detail="Verified email and approved KYC are required")
    salary_transaction_id = payload.get("salary_transaction_id")
    if not isinstance(salary_transaction_id, str) or not salary_transaction_id:
        raise HTTPException(status_code=422, detail="salary_transaction_id is required")
    try:
        plan = create_split_preview(
            db, user_id=profile.id, salary_transaction_id=salary_transaction_id
        )
    except SplitRunError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return _serialize(plan.run, list(plan.items))


@router.post("/{run_id}/execute")
def execute_split_run(
    run_id: str,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    if not profile.email_verified or profile.kyc_status != "approved":
        raise HTTPException(status_code=403, detail="Verified email and approved KYC are required")
    try:
        run = execute_internal_wallet_allocations(db, user_id=profile.id, run_id=run_id)
    except SplitExecutionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    items = db.scalars(
        select(SplitRunItem).where(SplitRunItem.split_run_id == run.id)
        .order_by(SplitRunItem.priority, SplitRunItem.created_at)
    ).all()
    result = _serialize(run, items)
    result["execution_status"] = "internal_wallet_ledger_only"
    result["ledger_posted"] = any(item.status == "successful" for item in items)
    result["money_moved"] = False
    return result


@router.get("/{run_id}")
def get_split_run(
    run_id: str,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    run = db.scalar(
        select(SplitRun).where(SplitRun.id == run_id, SplitRun.user_id == profile.id)
    )
    if run is None:
        raise HTTPException(status_code=404, detail="Split run not found")
    items = db.scalars(
        select(SplitRunItem).where(SplitRunItem.split_run_id == run.id)
        .order_by(SplitRunItem.priority, SplitRunItem.created_at)
    ).all()
    return _serialize(run, items)
