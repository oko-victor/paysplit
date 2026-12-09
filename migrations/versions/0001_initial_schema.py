"""Initial PaySplit relational schema baseline.

Revision ID: 0001_initial_schema
Revises:
"""
from alembic import op

from app import models  # noqa: F401 - ensure every model is registered
from app.db import Base

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Initial baseline for a fresh database. Keep this revision immutable;
    # subsequent model changes must be represented by new Alembic revisions.
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
