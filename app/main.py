from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.resources import router as resources_router
from app.api.payments import router as payments_router
from app.api.split_runs import router as split_runs_router
from app.api.admin import router as admin_router
from app.api.receipts import router as receipts_router
from app.api.notifications import router as notifications_router
from app.core.config import settings


app = FastAPI(
    title=settings.app_name,
    version="0.5.0",
    description="Backend API for salary allocation, wallets, beneficiaries and split execution.",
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


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"name": settings.app_name, "docs": "/docs"}
