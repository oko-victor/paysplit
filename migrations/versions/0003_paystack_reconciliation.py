"""Store Paystack customer mapping and minimized webhook fields.

Revision ID: 0003_paystack_reconciliation
Revises: 0002_user_notifications
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_paystack_reconciliation"
down_revision = "0002_user_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    salary_columns = {column["name"] for column in inspector.get_columns("salary_accounts")}
    if "provider_customer_code" not in salary_columns:
        op.add_column(
            "salary_accounts",
            sa.Column("provider_customer_code", sa.String(length=120), nullable=True),
        )
    existing_indexes = {
        index["name"] for index in sa.inspect(bind).get_indexes("salary_accounts")
    }
    if "ix_salary_accounts_provider_customer_code" not in existing_indexes:
        op.create_index(
            "ix_salary_accounts_provider_customer_code",
            "salary_accounts",
            ["provider_customer_code"],
            unique=True,
        )

    event_columns = {column["name"] for column in sa.inspect(bind).get_columns("provider_webhook_events")}
    if "normalized_data" not in event_columns:
        op.add_column(
            "provider_webhook_events",
            sa.Column(
                "normalized_data",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
        )


def downgrade() -> None:
    op.drop_column("provider_webhook_events", "normalized_data")
    op.drop_index(
        "ix_salary_accounts_provider_customer_code",
        table_name="salary_accounts",
    )
    op.drop_column("salary_accounts", "provider_customer_code")
