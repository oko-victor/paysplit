"""Index worker queues and common ledger-history lookups.

Revision ID: 0009_worker_queue_indexes
Revises: 0008_worker_retry_schedule
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_worker_queue_indexes"
down_revision = "0008_worker_retry_schedule"
branch_labels = None
depends_on = None


_INDEXES = (
    (
        "ledger_transactions",
        "ix_ledger_transactions_type_status_created",
        ["transaction_type", "status", "created_at"],
    ),
    (
        "ledger_transactions",
        "ix_ledger_transactions_user_created",
        ["user_id", "created_at"],
    ),
    (
        "provider_webhook_events",
        "ix_provider_events_work_queue",
        ["provider", "processing_status", "next_attempt_at", "received_at"],
    ),
    (
        "split_runs",
        "ix_split_runs_status_created",
        ["status", "created_at"],
    ),
    (
        "beneficiary_payouts",
        "ix_beneficiary_payouts_work_queue",
        ["status", "next_attempt_at", "created_at"],
    ),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name, index_name, columns in _INDEXES:
        if not inspector.has_table(table_name):
            continue
        existing = {index["name"] for index in sa.inspect(bind).get_indexes(table_name)}
        if index_name not in existing:
            op.create_index(index_name, table_name, columns)


def downgrade() -> None:
    raise RuntimeError("Worker queue indexes are forward-only; restore a database backup to downgrade.")
