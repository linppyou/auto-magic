"""One current device session per installation, preserving per-account history."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column(
        "devices", sa.Column("signed_out", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    # 1.0.6 marked invalidated sessions using this prefix. Preserve last_seen_at.
    op.execute("UPDATE devices SET signed_out = TRUE WHERE token_digest LIKE 'revoked:%'")
    op.add_column("devices", sa.Column("installation_id", sa.String(36)))
    op.create_index("ix_devices_installation_id", "devices", ["installation_id"])
    op.create_table(
        "installations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("key_digest", sa.String(64), unique=True),
        sa.Column("current_device_id", sa.String(36), nullable=False, unique=True),
    )


def downgrade():
    op.drop_table("installations")
    op.drop_index("ix_devices_installation_id", table_name="devices")
    op.drop_column("devices", "installation_id")
    op.drop_column("devices", "signed_out")
