"""Keep workflow defaults and immutable versions separate from application installers."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table(
        "workflow_versions",
        sa.Column("workflow_id", sa.String(32), primary_key=True),
        sa.Column("version", sa.String(32), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("graph", sa.JSON(), nullable=False),
        sa.Column("published_by", sa.String(64), sa.ForeignKey("members.username"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
    )
    heads = op.create_table(
        "workflow_heads",
        sa.Column("workflow_id", sa.String(32), primary_key=True),
        sa.Column("version", sa.String(32)),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["workflow_id", "version"], ["workflow_versions.workflow_id", "workflow_versions.version"]
        ),
    )
    op.bulk_insert(heads, [{"workflow_id": "ads-onboarding", "version": None, "revision": 0}])


def downgrade():
    op.drop_table("workflow_heads")
    op.drop_table("workflow_versions")
