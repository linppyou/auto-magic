from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


class Member(Base):
    __tablename__ = "members"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(default=True)
    deleted_at: Mapped[datetime | None]


class WebSession(Base):
    __tablename__ = "web_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    member: Mapped[str] = mapped_column(ForeignKey("members.username"))
    expires_at: Mapped[datetime] = mapped_column(index=True)


class PairCode(Base):
    """Historical schema only. Login never issues or consumes pairing codes."""

    __tablename__ = "pair_codes"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    member: Mapped[str] = mapped_column(ForeignKey("members.username"))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Installation(Base):
    """Stable dashboard identity. Only the currently selected account is visible."""

    __tablename__ = "installations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key_digest: Mapped[str | None] = mapped_column(String(64), unique=True)
    current_device_id: Mapped[str] = mapped_column(String(36), unique=True)


class Device(Base):
    __tablename__ = "devices"
    device_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    alias: Mapped[str] = mapped_column(String(100))
    member: Mapped[str] = mapped_column(ForeignKey("members.username"), index=True)
    token_digest: Mapped[str] = mapped_column(String(64), unique=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    platform: Mapped[str] = mapped_column(String(16))
    arch: Mapped[str] = mapped_column(String(16))
    installation_id: Mapped[str | None] = mapped_column(String(36), index=True)
    signed_out: Mapped[bool] = mapped_column(default=False, server_default=false())
    registered_version: Mapped[str] = mapped_column(String(32))
    app_version: Mapped[str | None] = mapped_column(String(32))
    updater_version: Mapped[str] = mapped_column(String(32))
    last_policy_revision: Mapped[int] = mapped_column(BigInteger, default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(index=True)
    runtime: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    activity: Mapped[str | None] = mapped_column(String(16))


class TaskRun(Base):
    """One client-generated run. The highest sequence selects the current event."""

    __tablename__ = "task_runs"
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.device_id"))
    batch_id: Mapped[str] = mapped_column(String(32), index=True)
    row_number: Mapped[int]
    workflow_id: Mapped[str] = mapped_column(String(32))
    version: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime | None]
    latest_sequence: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16))
    received_at: Mapped[datetime] = mapped_column(index=True)
    __table_args__ = (
        Index("ix_task_runs_device_time", "device_id", "received_at"),
        Index("ix_task_runs_status_time", "status", "received_at"),
    )


class ReportedEvent(Base):
    __tablename__ = "task_events"
    run_id: Mapped[str] = mapped_column(ForeignKey("task_runs.run_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime]


class WorkflowVersion(Base):
    __tablename__ = "workflow_versions"
    workflow_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    graph: Mapped[dict] = mapped_column(JSON, deferred=True)
    published_by: Mapped[str] = mapped_column(ForeignKey("members.username"))
    published_at: Mapped[datetime]


class WorkflowHead(Base):
    __tablename__ = "workflow_heads"
    workflow_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[str | None] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (
        ForeignKeyConstraint(
            ["workflow_id", "version"], ["workflow_versions.workflow_id", "workflow_versions.version"]
        ),
    )


class Release(Base):
    __tablename__ = "app_releases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    version: Mapped[str] = mapped_column(String(32), unique=True)
    platform: Mapped[str] = mapped_column(String(16))
    arch: Mapped[str] = mapped_column(String(16))
    channel: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(BigInteger, unique=True)
    artifact_id: Mapped[str] = mapped_column(String(128), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    min_updater: Mapped[str] = mapped_column(String(32))
    db_schema: Mapped[int]
    signed_metadata: Mapped[bytes] = mapped_column(deferred=True)
    changelog: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(ForeignKey("members.username"))
    created_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    published_at: Mapped[datetime | None]


class Policy(Base):
    """An immutable record of one activation of a signed stable-channel build."""

    __tablename__ = "release_policies"
    release_id: Mapped[str] = mapped_column(ForeignKey("app_releases.id"), primary_key=True)
    published_by: Mapped[str] = mapped_column(ForeignKey("members.username"))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    preview_revision: Mapped[str] = mapped_column(String(64))
    initial_count: Mapped[int]


class Channel(Base):
    __tablename__ = "channels"
    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    active_id: Mapped[str | None] = mapped_column(ForeignKey("release_policies.release_id"))


class PluginHead(Base):
    __tablename__ = "plugin_heads"
    plugin: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)


class PluginRelease(Base):
    __tablename__ = "plugin_releases"
    plugin: Mapped[str] = mapped_column(ForeignKey("plugin_heads.plugin"), primary_key=True)
    version: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger)
    protocol: Mapped[int]
    min_client: Mapped[str] = mapped_column(String(32))
    max_client: Mapped[str | None] = mapped_column(String(32))
    artifact_id: Mapped[str] = mapped_column(String(128), unique=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    signed_metadata: Mapped[bytes] = mapped_column(deferred=True)
    changelog: Mapped[str] = mapped_column(Text)
    published_by: Mapped[str] = mapped_column(ForeignKey("members.username"))
    published_at: Mapped[datetime]
    __table_args__ = (
        Index("ix_plugin_releases_revision", "plugin", "revision", unique=True),
        Index("ix_plugin_releases_protocol_revision", "plugin", "protocol", "revision"),
    )


class Target(Base):
    __tablename__ = "release_targets"
    release_id: Mapped[str] = mapped_column(ForeignKey("release_policies.release_id"), primary_key=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.device_id"), primary_key=True)
    included_at: Mapped[datetime]
    latest_sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    stage: Mapped[str] = mapped_column(String(24), default="PENDING")
    error_code: Mapped[str | None] = mapped_column(String(64))
    last_report_at: Mapped[datetime | None]


class UpdateEvent(Base):
    __tablename__ = "update_events"
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.device_id"), primary_key=True)
    release_id: Mapped[str] = mapped_column(ForeignKey("release_policies.release_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    received_at: Mapped[datetime]


class Audit(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(64))
    resource: Mapped[str] = mapped_column(String(128))
    occurred_at: Mapped[datetime]
    changes: Mapped[dict] = mapped_column(JSON, default=dict)
    __table_args__ = (Index("ix_audit_resource_time", "resource", "occurred_at"),)
