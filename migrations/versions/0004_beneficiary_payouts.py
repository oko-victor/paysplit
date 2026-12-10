"""Add queued Paystack beneficiary payouts.

Revision ID: 0004_beneficiary_payouts
Revises: 0003_paystack_reconciliation
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_beneficiary_payouts"
down_revision = "0003_paystack_reconciliation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    beneficiary_columns = {
        column["name"] for column in sa.inspect(bind).get_columns("beneficiaries")
    }
    if "paystack_recipient_code" not in beneficiary_columns:
        op.add_column(
            "beneficiaries",
            sa.Column("paystack_recipient_code", sa.String(length=120), nullable=True),
        )
    existing_indexes = {
        index["name"] for index in sa.inspect(bind).get_indexes("beneficiaries")
    }
    if "ix_beneficiaries_paystack_recipient_code" not in existing_indexes:
        op.create_index(
            "ix_beneficiaries_paystack_recipient_code",
            "beneficiaries",
            ["paystack_recipient_code"],
            unique=True,
        )

    if not sa.inspect(bind).has_table("beneficiary_payouts"):
        op.create_table(
            "beneficiary_payouts",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "split_run_item_id",
                sa.String(length=36),
                sa.ForeignKey("split_run_items.id", ondelete="CASCADE"),
                nullable=False,
                unique=True,
            ),
            sa.Column("beneficiary_id", sa.String(length=36), nullable=False),
            sa.Column("amount_kobo", sa.Integer(), nullable=False),
            sa.Column("provider_reference", sa.String(length=120), nullable=False, unique=True),
            sa.Column("provider_transfer_code", sa.String(length=120), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("failure_reason", sa.String(length=160), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("amount_kobo > 0"),
        )
        op.create_index("ix_beneficiary_payouts_user_id", "beneficiary_payouts", ["user_id"])


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("beneficiary_payouts"):
        op.drop_index("ix_beneficiary_payouts_user_id", table_name="beneficiary_payouts")
        op.drop_table("beneficiary_payouts")
    existing_indexes = {
        index["name"] for index in sa.inspect(op.get_bind()).get_indexes("beneficiaries")
    }
    if "ix_beneficiaries_paystack_recipient_code" in existing_indexes:
        op.drop_index(
            "ix_beneficiaries_paystack_recipient_code",
            table_name="beneficiaries",
        )
    beneficiary_columns = {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("beneficiaries")
    }
    if "paystack_recipient_code" in beneficiary_columns:
        op.drop_column("beneficiaries", "paystack_recipient_code")
