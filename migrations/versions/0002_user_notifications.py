"""Add user in-app notifications.

Revision ID: 0002_user_notifications
Revises: 0001_initial_schema
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_user_notifications"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    if not sa.inspect(bind).has_table("notifications"):
        op.create_table(
            "notifications",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column(
                "user_id",
                sa.String(length=36),
                sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("notification_type", sa.String(length=60), nullable=False),
            sa.Column("title", sa.String(length=120), nullable=False),
            sa.Column("message", sa.String(length=500), nullable=False),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        )

    existing_indexes = {
        index["name"]
        for index in sa.inspect(bind).get_indexes("notifications")
    }

    if "ix_notifications_user_id" not in existing_indexes:
        op.create_index(
            "ix_notifications_user_id",
            "notifications",
            ["user_id"],
        )

    if "ix_notifications_user_created" not in existing_indexes:
        op.create_index(
            "ix_notifications_user_created",
            "notifications",
            ["user_id", "created_at"],
        )


def downgrade() -> None:
    # The initial schema migration may have created this table already.
    # Keep it intact to avoid dropping existing notification data.
    pass
