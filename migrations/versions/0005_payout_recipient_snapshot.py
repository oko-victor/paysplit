"""Persist the Paystack recipient used for each payout.

Revision ID: 0005_payout_recipient_snapshot
Revises: 0004_beneficiary_payouts
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_payout_recipient_snapshot"
down_revision = "0004_beneficiary_payouts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("beneficiary_payouts")
    }
    if "provider_recipient_code" not in columns:
        op.add_column(
            "beneficiary_payouts",
            sa.Column("provider_recipient_code", sa.String(length=120), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("beneficiary_payouts")
    }
    if "provider_recipient_code" in columns:
        op.drop_column("beneficiary_payouts", "provider_recipient_code")
