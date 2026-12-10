"""Widen and encrypt bank account details at rest.

Revision ID: 0006_encrypt_bank_details
Revises: 0005_payout_recipient_snapshot
"""
import json

from alembic import op
import sqlalchemy as sa

from app.core.encryption import (
    decrypt_field,
    encrypt_field,
    require_field_encryption_key,
)

revision = "0006_encrypt_bank_details"
down_revision = "0005_payout_recipient_snapshot"
branch_labels = None
depends_on = None


_FIELDS = (
    ("beneficiaries", "account_number", 20, 128),
    ("beneficiaries", "account_name", 160, 512),
    ("salary_accounts", "account_number", 20, 128),
    ("salary_accounts", "account_name", 160, 512),
)


def _encrypt_pending_webhook_details(bind) -> None:
    """Encrypt bank details in events queued by a pre-encryption deployment."""
    if not sa.inspect(bind).has_table("provider_webhook_events"):
        return
    table = sa.table(
        "provider_webhook_events",
        sa.column("id", sa.String()),
        sa.column("normalized_data", sa.JSON()),
    )
    for event_id, data in bind.execute(
        sa.select(table.c.id, table.c.normalized_data)
    ).all():
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict):
            continue
        updated = dict(data)
        changed = False
        for key in ("dedicated_account_number", "dedicated_account_name"):
            value = updated.get(key)
            if not isinstance(value, str):
                continue
            if value.startswith("enc:v1:"):
                # An existing ciphertext must always be validated against the
                # configured key. Re-encrypting it after a key mismatch would
                # silently make the stored value permanently unreadable.
                decrypt_field(value)
                continue
            updated[key] = encrypt_field(value)
            changed = True
        if changed:
            bind.execute(
                table.update()
                .where(table.c.id == event_id)
                .values(normalized_data=updated)
            )


def upgrade() -> None:
    require_field_encryption_key()
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name, column_name, old_length, new_length in _FIELDS:
        if not inspector.has_table(table_name):
            continue
        columns = {column["name"]: column for column in inspector.get_columns(table_name)}
        if column_name not in columns:
            continue
        current_length = getattr(columns[column_name]["type"], "length", None)
        if current_length != new_length:
            with op.batch_alter_table(table_name) as batch:
                batch.alter_column(
                    column_name,
                    existing_type=sa.String(length=current_length or old_length),
                    type_=sa.String(length=new_length),
                    existing_nullable=columns[column_name]["nullable"],
                )

    # Existing records are encrypted during migration when a key is configured.
    # Production startup separately requires that key; local development can keep
    # plaintext SQLite data when no key was configured.
    for table_name, column_name, _old_length, _new_length in _FIELDS:
        if not sa.inspect(bind).has_table(table_name):
            continue
        query = sa.text(
            f"SELECT id, {column_name} FROM {table_name} WHERE {column_name} IS NOT NULL"
        )
        for row_id, value in bind.execute(query).all():
            if value.startswith("enc:v1:"):
                # Fail closed on a key mismatch rather than treating ciphertext
                # as plaintext and wrapping it in another encryption layer.
                decrypt_field(value)
                continue
            encrypted = encrypt_field(value)
            if encrypted != value:
                bind.execute(
                    sa.text(
                        f"UPDATE {table_name} SET {column_name} = :value WHERE id = :id"
                    ),
                    {"value": encrypted, "id": row_id},
                )

    _encrypt_pending_webhook_details(bind)


def downgrade() -> None:
    raise RuntimeError(
        "Bank-detail encryption is forward-only. Restore a pre-migration backup "
        "and its matching FIELD_ENCRYPTION_KEY to roll back."
    )
