"""Add payment intents and per-user auto-split preference.

Revision ID: 0003_payment_intents
Revises: 0002_user_notifications
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_payment_intents"
down_revision = "0002_user_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    if not sa.inspect(bind).has_table("payment_intents"):
        op.create_table(
            "payment_intents",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("reference", sa.String(length=120), nullable=False),
            sa.Column("amount_kobo", sa.Integer(), nullable=False),
            sa.Column("currency", sa.String(length=3), nullable=False),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("reference", name="uq_payment_intent_reference"),
            sa.CheckConstraint("amount_kobo > 0", name="ck_payment_intent_amount_positive"),
            sa.CheckConstraint(
                "status IN ('pending', 'confirmed')", name="ck_payment_intent_status"
            ),
        )
        op.create_index(
            "ix_payment_intents_user_created",
            "payment_intents",
            ["user_id", "created_at"],
        )

    columns = {column["name"] for column in sa.inspect(bind).get_columns("user_profiles")}
    if "auto_split_enabled" not in columns:
        op.add_column(
            "user_profiles",
            sa.Column(
                "auto_split_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("user_profiles")}
    if "auto_split_enabled" in columns:
        op.drop_column("user_profiles", "auto_split_enabled")
    if sa.inspect(bind).has_table("payment_intents"):
        op.drop_table("payment_intents")
