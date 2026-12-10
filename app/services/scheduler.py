"""Background scheduler for recurring PaySplit work.

Currently it retries reconciliation of stored ``charge.success`` webhook
events that could not be reconciled when the webhook arrived (for example,
because the matching payment intent had not been created yet). The loop is
started by the FastAPI lifespan and stops cleanly on shutdown.
"""
import asyncio
import logging

from app.core.config import settings
from app.db import SessionLocal
from app.services.reconciliation import reconcile_pending_events

logger = logging.getLogger(__name__)


async def run_forever(poll_interval_seconds: int) -> None:
    while True:
        await asyncio.sleep(poll_interval_seconds)
        try:
            db = SessionLocal()
            try:
                reconciled = await asyncio.to_thread(reconcile_pending_events, db)
                if reconciled:
                    logger.info("Scheduler reconciled %d provider events", len(reconciled))
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduler pass failed; will retry on next tick")


def start_scheduler() -> asyncio.Task | None:
    if not settings.scheduler_enabled or settings.scheduler_interval_seconds <= 0:
        return None
    return asyncio.create_task(
        run_forever(settings.scheduler_interval_seconds),
        name="paysplit-reconciliation-scheduler",
    )
