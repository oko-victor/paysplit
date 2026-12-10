from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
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
from app.core.encryption import require_field_encryption_key
from app.db import get_db

require_field_encryption_key()


app = FastAPI(
    title=settings.app_name,
    version="0.5.0",
    description="Backend API for salary allocation, wallets, beneficiaries and split execution.",
)


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(_request, error: RequestValidationError):
    """Return validation details without echoing submitted secrets or bank data."""
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {
                    "loc": item.get("loc", ()),
                    "msg": item.get("msg", "Invalid value"),
                    "type": item.get("type", "value_error"),
                }
                for item in error.errors()
            ]
        },
    )

cors_origins = [
    origin.strip()
    for origin in settings.cors_allowed_origins.split(",")
    if origin.strip()
]
if "*" in cors_origins:
    raise ValueError("CORS_ALLOWED_ORIGINS must list explicit origins; wildcard is not allowed")
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Content-Disposition"],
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
