from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.db import get_db
from app.models import SplitRun, SplitRunItem, UserProfile
from app.services.split_runs import SplitRunError, create_split_preview
from app.services.split_execution import SplitExecutionError, execute_internal_wallet_allocations

router = APIRouter(prefix="/split-runs", tags=["split runs"])


class SplitRunPreviewRequest(BaseModel):
    salary_transaction_id: str = Field(min_length=1, max_length=36)


class SplitRunItemResponse(BaseModel):
    rule_id: str
    destination_type: str
    destination_id: str
    priority: int
    requested_kobo: int
    available_kobo: int
    status: str


class SplitRunResponse(BaseModel):
    id: str
    salary_transaction_id: str
    salary_amount_kobo: int
    allocated_kobo: int
    remaining_kobo: int
    status: str
    execution_status: str
    provider_mode: str
    ledger_posted: bool
    money_moved: bool
    items: list[SplitRunItemResponse]


def _serialize(run: SplitRun, items: list[SplitRunItem]) -> dict:
    is_preview = run.status == "planned"
    ledger_posted = any(item.status in {
        "successful", "payout_queued", "payout_initiated",
        "payout_successful", "payout_failed", "payout_reversed",
    } for item in items)
    return {
        "id": run.id,
        "salary_transaction_id": run.salary_transaction_id,
        "salary_amount_kobo": run.salary_amount_kobo,
        "allocated_kobo": run.allocated_kobo,
        "remaining_kobo": run.remaining_kobo,
        "status": run.status,
        "execution_status": (
            "planned_for_automatic_processing" if is_preview else "test_mode_execution"
        ),
        "provider_mode": "test",
        "ledger_posted": ledger_posted,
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


@router.post("/preview", status_code=201, response_model=SplitRunResponse)
def preview_split(
    payload: SplitRunPreviewRequest,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    """Persist the salary plan; the worker will execute eligible plans automatically."""
    if not profile.email_verified or profile.kyc_status != "approved":
        raise HTTPException(status_code=403, detail="Verified email and approved KYC are required")
    try:
        plan = create_split_preview(
            db,
            user_id=profile.id,
            salary_transaction_id=payload.salary_transaction_id,
        )
    except SplitRunError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return _serialize(plan.run, list(plan.items))


@router.post("/{run_id}/execute", response_model=SplitRunResponse)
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
    result["execution_status"] = "test_mode_provider_and_ledger"
    result["ledger_posted"] = any(
        item.status in {
            "successful", "payout_queued", "payout_initiated",
            "payout_successful", "payout_failed", "payout_reversed",
        }
        for item in items
    )
    result["provider_mode"] = "test"
    result["money_moved"] = False
    return result


@router.get("/{run_id}", response_model=SplitRunResponse)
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
