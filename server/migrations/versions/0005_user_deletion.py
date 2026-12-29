"""Retain account identity for device and audit history after deletion."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.add_column("members", sa.Column("deleted_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("members", "deleted_at")
