import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.auth import router as auth_router
from app.api.resources import router as resources_router
from app.api.payments import router as payments_router
from app.api.split_runs import router as split_runs_router
from app.api.admin import router as admin_router
from app.api.receipts import router as receipts_router
from app.api.notifications import router as notifications_router
from app.core.config import settings
from app.db import get_db
from app.services.scheduler import start_scheduler


@asynccontextmanager
async def lifespan(_: FastAPI):
    scheduler_task = start_scheduler()
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
            await asyncio.gather(scheduler_task, return_exceptions=True)


app = FastAPI(
    title=settings.app_name,
    version="0.6.0",
    description="Backend API for salary allocation, wallets, beneficiaries and split execution.",
    lifespan=lifespan,
)

# The API is consumed by separate web and mobile clients, so cross-origin
# browser requests must be allowed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(resources_router)
app.include_router(payments_router)
app.include_router(split_runs_router)
app.include_router(admin_router)
app.include_router(receipts_router)
app.include_router(notifications_router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok", "environment": settings.app_env}


@app.get("/ready", tags=["system"])
def readiness(db: Session = Depends(get_db)) -> dict[str, str]:
    """Report readiness only when the configured database can answer a query."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error
    return {"status": "ready"}


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"name": settings.app_name, "docs": "/docs"}
