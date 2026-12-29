"""Client resource snapshots and append-only, redacted task histories."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.add_column("devices", sa.Column("runtime", sa.JSON(none_as_null=True)))
    op.add_column("devices", sa.Column("activity", sa.String(16)))
    op.create_table(
        "task_runs",
        sa.Column("run_id", sa.String(32), primary_key=True),
        sa.Column("device_id", sa.String(36), sa.ForeignKey("devices.device_id"), nullable=False),
        sa.Column("batch_id", sa.String(32), nullable=False),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("workflow_id", sa.String(32), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("latest_sequence", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_task_runs_batch_id", "task_runs", ["batch_id"])
    op.create_index("ix_task_runs_received_at", "task_runs", ["received_at"])
    op.create_index("ix_task_runs_device_time", "task_runs", ["device_id", "received_at"])
    op.create_index("ix_task_runs_status_time", "task_runs", ["status", "received_at"])
    op.create_table(
        "task_events",
        sa.Column("run_id", sa.String(32), sa.ForeignKey("task_runs.run_id"), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), primary_key=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("task_events")
    op.drop_table("task_runs")
    op.drop_column("devices", "activity")
    op.drop_column("devices", "runtime")
