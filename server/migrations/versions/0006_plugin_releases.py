"""Store immutable, signed plugin releases separately from desktop builds."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade():
    heads = op.create_table(
        "plugin_heads",
        sa.Column("plugin", sa.String(32), primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False),
    )
    op.bulk_insert(heads, [{"plugin": "automa", "revision": 0}])
    op.create_table(
        "plugin_releases",
        sa.Column("plugin", sa.String(32), sa.ForeignKey("plugin_heads.plugin"), primary_key=True),
        sa.Column("version", sa.String(32), primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.Column("protocol", sa.Integer, nullable=False),
        sa.Column("min_client", sa.String(32), nullable=False),
        sa.Column("max_client", sa.String(32), nullable=True),
        sa.Column("artifact_id", sa.String(128), nullable=False, unique=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger, nullable=False),
        sa.Column("signed_metadata", sa.LargeBinary, nullable=False),
        sa.Column("changelog", sa.Text, nullable=False),
        sa.Column("published_by", sa.String(64), sa.ForeignKey("members.username"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_plugin_releases_revision", "plugin_releases", ["plugin", "revision"], unique=True
    )
    op.create_index(
        "ix_plugin_releases_protocol_revision", "plugin_releases", ["plugin", "protocol", "revision"]
    )


def downgrade():
    op.drop_table("plugin_releases")
    op.drop_table("plugin_heads")
