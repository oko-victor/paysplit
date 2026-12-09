from fastapi import FastAPI

from app.api.auth import router as auth_router
from app.api.resources import router as resources_router
from app.api.payments import router as payments_router
from app.api.split_runs import router as split_runs_router
from app.core.config import settings
from app.db import Base, engine
from app import models  # noqa: F401 - registers SQLAlchemy models


app = FastAPI(
    title=settings.app_name,
    version="0.5.0",
    description="Backend API for salary allocation, wallets, beneficiaries and split execution.",
)

app.include_router(auth_router)
app.include_router(resources_router)
app.include_router(payments_router)
app.include_router(split_runs_router)


@app.on_event("startup")
def create_database_tables() -> None:
    # Initial assessment bootstrap. Production deployments should use Alembic migrations.
    Base.metadata.create_all(bind=engine)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok", "environment": settings.app_env}


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"name": settings.app_name, "docs": "/docs"}
