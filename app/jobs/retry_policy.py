"""Persisted retry timing for provider work processed by the polling worker."""
from datetime import datetime, timedelta, timezone
import random

from sqlalchemy import or_


def retry_is_due(model, now: datetime | None = None):
    current = now or datetime.now(timezone.utc)
    return or_(model.next_attempt_at.is_(None), model.next_attempt_at <= current)


def next_retry_time(retry_count: int, now: datetime | None = None) -> datetime:
    """Return exponential backoff from 30 seconds up to one hour with jitter."""
    current = now or datetime.now(timezone.utc)
    exponent = min(max(retry_count - 1, 0), 10)
    base_seconds = min(30 * (2 ** exponent), 3000)
    delay_seconds = random.uniform(base_seconds * 0.8, base_seconds * 1.2)
    return current + timedelta(seconds=delay_seconds)
