"""Use 64-bit integers for persisted minor-unit money amounts.

Revision ID: 0007_bigint_money_amounts
Revises: 0006_encrypt_bank_details
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_bigint_money_amounts"
down_revision = "0006_encrypt_bank_details"
branch_labels = None
depends_on = None


_AMOUNT_COLUMNS = (
    ("wallets", "target_amount_kobo"),
    ("split_rules", "fixed_amount_kobo"),
    ("ledger_entries", "amount_kobo"),
    ("split_runs", "salary_amount_kobo"),
    ("split_runs", "allocated_kobo"),
    ("split_runs", "remaining_kobo"),
    ("provider_webhook_events", "amount_kobo"),
    ("split_run_items", "requested_kobo"),
    ("split_run_items", "available_kobo"),
    ("beneficiary_payouts", "amount_kobo"),
)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name, column_name in _AMOUNT_COLUMNS:
        if not inspector.has_table(table_name):
            continue
        columns = {column["name"]: column for column in inspector.get_columns(table_name)}
        if column_name not in columns:
            continue
        current_type = columns[column_name]["type"]
        if isinstance(current_type, sa.BigInteger):
            continue
        with op.batch_alter_table(table_name) as batch:
            batch.alter_column(
                column_name,
                existing_type=current_type,
                type_=sa.BigInteger(),
                existing_nullable=columns[column_name]["nullable"],
            )


def downgrade() -> None:
    raise RuntimeError(
        "Money columns are forward-only. Restore a backup to downgrade safely."
    )
