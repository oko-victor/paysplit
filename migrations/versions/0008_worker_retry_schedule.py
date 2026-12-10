"""Persist bounded retry schedules for provider reconciliation work.

Revision ID: 0008_worker_retry_schedule
Revises: 0007_bigint_money_amounts
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_worker_retry_schedule"
down_revision = "0007_bigint_money_amounts"
branch_labels = None
depends_on = None


_TABLES = ("provider_webhook_events", "beneficiary_payouts")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name in _TABLES:
        if not inspector.has_table(table_name):
            continue
        columns = {column["name"] for column in inspector.get_columns(table_name)}
        with op.batch_alter_table(table_name) as batch:
            if "retry_count" not in columns:
                batch.add_column(
                    sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False)
                )
            if "next_attempt_at" not in columns:
                batch.add_column(sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
            if "last_error_code" not in columns:
                batch.add_column(sa.Column("last_error_code", sa.String(length=80), nullable=True))


def downgrade() -> None:
    raise RuntimeError("Worker retry state is forward-only; restore a database backup to downgrade.")
