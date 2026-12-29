import secrets
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import and_, func, or_, select, update

from contracts.ads_catalog import WORKFLOW_ID
from contracts.tasks import Runtime

from .auth import DB, Admin, Login, Machine, Now, User, authenticate, digest
from .catalog import (
    ONLINE_WINDOW,
    Pagination,
    active_release,
    compatible,
    current_device,
    get_release,
    include_device,
    insert_once,
    lock_channel,
    status_of,
)
from .db import utc
from .installations import attach_legacy_session, select_installation
from .models import Audit, Device, Target, UpdateEvent, WorkflowHead

router = APIRouter()
Version = Annotated[str, StringConstraints(pattern=r"^(0|[1-9][0-9]{0,8})(\.(0|[1-9][0-9]{0,8})){2}$")]
PositiveIndex = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class MachineInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: UUID
    installation_key: UUID | None = Field(default=None, repr=False)
    platform: Literal["windows", "macos"]
    arch: Literal["x64", "arm64"]
    app_version: Version
    updater_version: Version

    @model_validator(mode="after")
    def supported_arch(self) -> Self:
        if self.platform == "windows" and self.arch != "x64":
            raise ValueError("Windows 客户端仅支持 x64")
        return self


class DeviceLogin(MachineInfo, Login):
    alias: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\p{Cc}]+$"),
    ]


class DeviceLogout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    installation_key: UUID | None = Field(default=None, repr=False)


class Heartbeat(MachineInfo):
    last_policy_revision: int = Field(ge=0, le=2**63 - 1, strict=True)
    runtime: Runtime | None = None


def activity_of(runtime: Runtime | None):
    if runtime is None:
        return None
    if runtime.blocked_reason:
        return "BLOCKED"
    if runtime.running:
        return "RUNNING"
    return "QUEUED" if runtime.queued else "IDLE"


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: UUID
    release_id: UUID
    policy_revision: PositiveIndex
    update_id: UUID
    sequence: PositiveIndex
    from_version: Version
    target_version: Version
    actual_version: Version
    stage: Literal["DOWNLOADING", "WAITING_IDLE", "INSTALLING", "SUCCEEDED", "FAILED", "ROLLED_BACK"]
    occurred_at: AwareDatetime
    error_code: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")


@router.post("/ingest/login")
def login(body: DeviceLogin, db: DB, now: Now, request: Request):
    user = authenticate(db, body)
    device_id = str(body.device_id)
    token = secrets.token_urlsafe(32)
    # First login and publication both change the stable-channel population.
    # Serialize even when there is no existing device row to lock.
    lock_channel(db)
    device = db.get(Device, device_id, with_for_update=True)
    if device is None:
        device = Device(device_id=device_id, member=user.username, registered_version=body.app_version)
    elif device.member != user.username:
        raise HTTPException(409, "此设备已归属其他账号")
    elif not device.enabled:
        raise HTTPException(403, "此设备已被管理员停用")
    previous_member = select_installation(
        db, device, str(body.installation_key) if body.installation_key else None
    )
    device.signed_out = False
    device.runtime = device.activity = None
    # Rotate in place. Heartbeat and release records must survive re-login.
    device.alias = body.alias
    device.platform = body.platform
    device.arch = body.arch
    device.updater_version = body.updater_version
    device.token_digest = digest(token)
    db.add(device)
    db.flush()
    current = active_release(db)
    if current and compatible(device, current):
        include_device(db, current, device, now)
    db.add(Audit(actor=user.username, action="device_login", resource=device_id, occurred_at=now))
    db.commit()
    request.app.state.presence.changed(user.username, previous_member or user.username)
    result = {"device_id": device_id, "token": token, "member": user.username}
    if device.installation_id:
        result["installation_id"] = device.installation_id
    return result


@router.post("/ingest/logout", status_code=204)
def logout(device: Machine, db: DB, now: Now, request: Request, body: DeviceLogout | None = None):
    previous_member = attach_legacy_session(
        db, device, str(body.installation_key) if body and body.installation_key else None
    )
    # The existing column is non-null and unique. A tombstone outside the
    # hex digest alphabet can never authenticate. Compare-and-swap prevents an
    # in-flight logout for an old token from revoking a concurrent new login.
    revoked = db.scalar(
        update(Device)
        .where(
            Device.device_id == device.device_id,
            Device.enabled,
            Device.token_digest == device.token_digest,
        )
        .values(
            token_digest="revoked:" + secrets.token_hex(28), signed_out=True, runtime=None, activity=None
        )
        .returning(Device.device_id)
    )
    if not revoked:
        raise HTTPException(401, "设备凭据无效")
    db.add(
        Audit(actor=device.member, action="device_logout", resource=device.device_id, occurred_at=now)
    )
    db.commit()
    request.app.state.presence.changed(device.member, previous_member or device.member)


@router.post("/ingest/heartbeat")
def heartbeat(body: Heartbeat, device: Machine, db: DB, now: Now, request: Request):
    if str(body.device_id) != device.device_id:
        raise HTTPException(403, "设备身份不匹配")
    # Attach an authenticated legacy session on upgrade, even without a new login.
    before = status_of(device, now)
    previous_state = device.activity, device.platform, device.arch
    # Older source builds always reported Windows. Correct the stored platform
    # under the same publication lock used when a device first registers.
    if (device.platform, device.arch) != (body.platform, body.arch):
        lock_channel(db)
    previous_member = attach_legacy_session(
        db, device, str(body.installation_key) if body.installation_key else None
    )
    # A delayed request must not overwrite a newer heartbeat or outlive its token.
    presented = device.token_digest
    db.execute(
        update(Device)
        .where(
            Device.device_id == device.device_id,
            Device.enabled,
            Device.token_digest == presented,
            ~Device.signed_out,
            or_(Device.last_seen_at.is_(None), Device.last_seen_at <= now),
        )
        .values(
            last_seen_at=now,
            platform=body.platform,
            arch=body.arch,
            app_version=body.app_version,
            updater_version=body.updater_version,
            last_policy_revision=body.last_policy_revision,
            runtime=body.runtime.model_dump(mode="json") if body.runtime else None,
            activity=activity_of(body.runtime),
        )
        .execution_options(synchronize_session=False)
    )
    db.refresh(device)
    if not device.enabled or device.token_digest != presented:
        raise HTTPException(401, "设备凭据无效")
    current = active_release(db)
    if current and compatible(device, current) and not db.get(Target, (current.id, device.device_id)):
        include_device(db, current, device, now)
    db.commit()
    if (
        before != "ONLINE"
        or previous_member
        or previous_state != (device.activity, device.platform, device.arch)
    ):
        request.app.state.presence.changed(device.member, previous_member or device.member)
    return {"received_at": now, "workflow_revision": db.get(WorkflowHead, WORKFLOW_ID).revision}


@router.post("/ingest/update-events")
def update_event(body: Event, device: Machine, db: DB, now: Now):
    if str(body.device_id) != device.device_id:
        raise HTTPException(403, "设备身份不匹配")
    release_id = str(body.release_id)
    if not db.get(Target, (release_id, device.device_id)):
        raise HTTPException(403, "设备不在本次发布范围")
    release = get_release(db, release_id)
    if (device.platform, device.arch) != (release.platform, release.arch):
        raise HTTPException(403, "设备平台与发布目标不符")
    payload = body.model_dump(mode="json")
    key = (device.device_id, release_id, body.sequence)
    accepted = insert_once(
        db,
        UpdateEvent,
        device_id=device.device_id,
        release_id=release_id,
        sequence=body.sequence,
        payload=payload,
        received_at=now,
    )
    if not accepted:
        if db.get(UpdateEvent, key).payload != payload:
            db.add(
                Audit(
                    actor=device.device_id,
                    action="update_event_conflict",
                    resource=release_id,
                    occurred_at=now,
                    changes={"sequence": body.sequence},
                )
            )
            db.commit()
            raise HTTPException(409, "同一更新事件序号内容不一致")
        return {"sequence": body.sequence}
    if body.policy_revision != release.revision or body.target_version != release.version:
        raise HTTPException(422, "版本或发布修订不匹配")
    if body.stage == "SUCCEEDED" and body.actual_version != release.version:
        raise HTTPException(422, "升级成功时实际版本必须与目标版本一致")
    db.execute(
        update(Target)
        .where(
            Target.device_id == device.device_id,
            Target.release_id == release_id,
            Target.latest_sequence < body.sequence,
        )
        .values(
            latest_sequence=body.sequence,
            stage=body.stage,
            error_code=body.error_code,
            last_report_at=now,
        )
    )
    db.commit()
    return {"sequence": body.sequence}


def device_info(device, target, release, now):
    status = status_of(device, now)
    return {
        "device_id": device.installation_id or device.device_id,
        "alias": device.alias,
        "member": None if device.signed_out else device.member,
        "platform": device.platform,
        "arch": device.arch,
        "status": status,
        "runtime": device.runtime if status == "ONLINE" else None,
        "activity": device.activity if status == "ONLINE" else None,
        "last_seen_at": utc(device.last_seen_at),
        "app_version": device.app_version,
        "updater_version": device.updater_version,
        "target_version": release.version if release else None,
        "stage": target.stage if target else ("PENDING" if release else None),
        "error_code": target.error_code if target else None,
    }


@router.get("/dashboard/devices")
def devices(
    user: User,
    db: DB,
    now: Now,
    pagination: Pagination,
    status: Literal["ONLINE", "OFFLINE", "NEVER"] | None = None,
    activity: Literal["RUNNING", "QUEUED", "IDLE", "BLOCKED"] | None = None,
    version: Version | None = None,
    q: Annotated[str | None, Query(max_length=100, pattern=r"^[^\p{Cc}]*$")] = None,
):
    current = active_release(db)
    stmt = (
        select(Device, Target)
        .outerjoin(
            Target,
            and_(
                Target.device_id == Device.device_id,
                Target.release_id == (current.id if current else None),
            ),
        )
        .where(Device.enabled, current_device())
        .order_by(Device.alias, Device.device_id)
    )
    if user.role != "admin":
        stmt = stmt.where(Device.member == user.username)
    online = and_(~Device.signed_out, Device.last_seen_at >= now - ONLINE_WINDOW)
    if activity:
        stmt = stmt.where(online, Device.activity == activity)
    if status:
        stmt = stmt.where(
            {
                "NEVER": and_(~Device.signed_out, Device.last_seen_at.is_(None)),
                "ONLINE": online,
                "OFFLINE": or_(Device.signed_out, Device.last_seen_at < now - ONLINE_WINDOW),
            }[status]
        )
    if version:
        stmt = stmt.where(Device.app_version == version)
    if q:
        stmt = stmt.where(
            or_(
                and_(~Device.signed_out, Device.member.icontains(q, autoescape=True)),
                Device.alias.icontains(q, autoescape=True),
            )
        )

    def serialize(device, target):
        if not current or not compatible(device, current):
            return device_info(device, None, None, now)
        return device_info(device, target, current, now)

    return pagination.read(db, stmt, serialize)


@router.get("/admin/releases/{release_id}/devices")
def release_devices(release_id: str, user: Admin, db: DB, now: Now, pagination: Pagination):
    release = get_release(db, release_id)
    # Multiple account rows can carry valid history for one installation.
    # Select its latest reported stage before pagination, retaining all raw events.
    machine = func.coalesce(Device.installation_id, Device.device_id)
    ranked = (
        select(
            machine.label("machine"),
            Target.device_id.label("source"),
            func.row_number()
            .over(
                partition_by=machine,
                order_by=(
                    Target.last_report_at.desc().nulls_last(),
                    Target.included_at.desc(),
                    Target.device_id,
                ),
            )
            .label("priority"),
        )
        .join(Device, Device.device_id == Target.device_id)
        .where(Target.release_id == release_id)
        .subquery()
    )
    stmt = (
        select(Device, Target)
        .select_from(Device)
        .join(ranked, and_(ranked.c.machine == machine, ranked.c.priority == 1))
        .join(Target, and_(Target.device_id == ranked.c.source, Target.release_id == release_id))
        .where(current_device(), Device.platform == release.platform, Device.arch == release.arch)
        .order_by(machine)
    )
    return pagination.read(db, stmt, lambda device, target: device_info(device, target, release, now))
