"""Allow-listed client telemetry. Never accept workflow inputs or arbitrary log text."""

from typing import Annotated, Literal, Self, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .ads_catalog import WORKFLOW_ID
from .release import version_tuple

TaskId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
AdsStatus = Literal[
    "completed",
    "paused",
    "reviewing",
    "verified",
    "rejected",
    "supplement",
    "api_pending",
    "api_approved",
    "api_denied",
    "api_test",
    "api_disabled",
]
TaskStatus = Literal["queued", "running", "previewed", "failed", "unknown", "cancelled", AdsStatus]
AdsStep = Literal[
    "ads_target",
    "ads_business",
    "ads_settings",
    "ads_billing",
    "ads_verification",
    "ads_review",
    "ads_api",
]
Step = Literal[
    "queue",
    "resources",
    "prepare",
    "authorize",
    "open",
    "connect",
    "execute",
    "verify",
    "close",
    "finish",
    AdsStep,
]
ErrorCode = Literal[
    "BUNDLE",
    "AUTHORIZATION",
    "OPEN",
    "CONNECT",
    "EXECUTION",
    "UNCONFIRMED",
    "MISMATCH",
    "CLEANUP",
    "INTERNAL",
    "INTERRUPTED",
    "CANCELLED",
    "RESOURCE_TIMEOUT",
]
BlockedReason = Literal["cpu", "memory", "unavailable"]
MAX_CONCURRENCY = 32


class Runtime(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cpu_percent: int | None = Field(ge=0, le=100, strict=True)
    available_mb: int | None = Field(ge=0, le=2**31 - 1, strict=True)
    max_concurrency: int = Field(ge=1, le=MAX_CONCURRENCY, strict=True)
    running: int = Field(ge=0, le=MAX_CONCURRENCY, strict=True)
    queued: int = Field(ge=0, le=1_000_000, strict=True)
    blocked_reason: BlockedReason | None = None

    @model_validator(mode="after")
    def check_limit(self) -> Self:
        if self.running > self.max_concurrency:
            raise ValueError("运行数超过并发上限")
        return self


class TaskEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: TaskId
    batch_id: TaskId
    row_number: int = Field(ge=1, le=1_000_000, strict=True)
    workflow_id: Literal["registration", "grouped", "ads-onboarding"]
    version: str = Field(max_length=32)
    sequence: int = Field(ge=1, le=2**31 - 1, strict=True)
    occurred_at: AwareDatetime
    step: Step
    status: TaskStatus
    error_code: ErrorCode | None = None
    failed_step: Step | None = None
    needs_check: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_step(self) -> Self:
        if self.workflow_id == WORKFLOW_ID:
            version_tuple(self.version)
            if self.status == "previewed":
                raise ValueError("开户任务不能上报为预览完成")
        elif (
            self.version != "1.0.0"
            or self.status in get_args(AdsStatus)
            or self.step in get_args(AdsStep)
            or self.failed_step in get_args(AdsStep)
        ):
            raise ValueError("演示流程版本或步骤无效")
        if self.step == "finish":
            if self.status in ("queued", "running"):
                raise ValueError("缺少任务终态")
        elif (
            self.status not in ("queued", "running")
            or self.error_code
            or self.failed_step
            or self.needs_check
        ):
            raise ValueError("任务尚未结束")
        if self.status == "queued" and self.step not in ("queue", "resources"):
            raise ValueError("排队步骤不正确")
        return self


class TaskReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: UUID
    events: list[TaskEvent] = Field(min_length=1, max_length=100)
