from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.dependencies import current_profile
from app.db import get_db
from app.models import Notification, UserProfile

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _notification_dict(item: Notification):
    return {
        "id": item.id,
        "type": item.notification_type,
        "title": item.title,
        "message": item.message,
        "data": item.data,
        "is_read": item.is_read,
        "created_at": item.created_at,
        "read_at": item.read_at,
    }


@router.get("")
def list_notifications(
    limit: int = 50,
    offset: int = 0,
    unread_only: bool = False,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    if limit < 1 or limit > 100 or offset < 0:
        raise HTTPException(status_code=422, detail="limit must be 1-100 and offset cannot be negative")

    query = select(Notification).where(Notification.user_id == profile.id)
    count_query = select(func.count(Notification.id)).where(Notification.user_id == profile.id)
    if unread_only:
        query = query.where(Notification.is_read.is_(False))
        count_query = count_query.where(Notification.is_read.is_(False))

    items = db.scalars(
        query.order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    unread_count = db.scalar(
        select(func.count(Notification.id)).where(
            Notification.user_id == profile.id,
            Notification.is_read.is_(False),
        )
    ) or 0
    total = db.scalar(count_query) or 0
    return {
        "items": [_notification_dict(item) for item in items],
        "total": total,
        "unread_count": unread_count,
        "limit": limit,
        "offset": offset,
    }


@router.patch("/{notification_id}/read")
def mark_notification_read(
    notification_id: str,
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Notification).where(
        Notification.id == notification_id,
        Notification.user_id == profile.id,
    ))
    if item is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    if not item.is_read:
        item.is_read = True
        item.read_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(item)
    return _notification_dict(item)


@router.post("/read-all")
def mark_all_notifications_read(
    profile: UserProfile = Depends(current_profile),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    result = db.execute(
        update(Notification)
        .where(
            Notification.user_id == profile.id,
            Notification.is_read.is_(False),
        )
        .values(is_read=True, read_at=now)
    )
    db.commit()
    return {"updated": result.rowcount or 0}
