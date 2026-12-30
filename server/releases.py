"""Admin-only publication and device-scoped access to immutable builds."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from contracts.archive import validate
from contracts.release import MAX_METADATA_BYTES, verify_bundle, version_tuple

from .auth import DB, Admin, Machine, Now, digest
from .catalog import (
    Pagination,
    active_release,
    compatible,
    current_device,
    get_release,
    include_device,
    lock_channel,
    status_of,
)
from .db import utc
from .models import Audit, Device, Policy, Release, Target

router = APIRouter()


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    changelog: str = Field(min_length=1, max_length=4000)


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_revision: str = Field(min_length=1, max_length=128)


def clean_notes(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise HTTPException(422, "请输入有效的更新说明")
    return value.strip()


def release_info(release, published_by=None):
    return {
        "id": release.id,
        "version": release.version,
        "platform": release.platform,
        "arch": release.arch,
        "channel": release.channel,
        "changelog": release.changelog,
        "status": release.status,
        "created_by": release.created_by,
        "published_by": published_by,
        "created_at": utc(release.created_at),
        "published_at": utc(release.published_at),
        "revision": release.revision,
        "size": release.size,
        "sha256": release.sha256,
    }


@router.get("/admin/releases")
def releases(user: Admin, db: DB, pagination: Pagination):
    stmt = (
        select(Release, Policy.published_by)
        .outerjoin(Policy)
        .order_by(Release.created_at.desc(), Release.id)
    )
    return pagination.read(db, stmt, release_info)


@router.get("/admin/releases/{release_id}")
def details(release_id: str, user: Admin, db: DB):
    release = get_release(db, release_id)
    policy = db.get(Policy, release_id)
    return release_info(release, policy.published_by if policy else None)


def verify(metadata, package, settings):
    if not settings.trusted_root.is_file():
        raise HTTPException(503, "服务端未配置信任根")
    try:
        return verify_bundle(metadata, package, settings.trusted_root)
    except ValueError:
        raise HTTPException(422, "签名、有效期、版本策略或更新包校验失败") from None


def artifact_path(settings, release: Release) -> Path:
    # Never use an uploaded filename or request path as a local path.
    return settings.data_dir / "packages" / release.sha256


def check_archive(path: Path):
    try:
        with ZipFile(path) as file:
            validate(file)  # Includes a non-empty AutoMagicApp.exe at the archive root.
    except (BadZipFile, NotImplementedError, ValueError):
        raise HTTPException(422, "更新包路径、格式或主程序无效") from None


@router.post("/admin/releases")
def upload(
    package: UploadFile,
    metadata: UploadFile,
    changelog: Annotated[str, Form(min_length=1, max_length=4000)],
    user: Admin,
    db: DB,
    now: Now,
    request: Request,
):
    settings = request.app.state.settings
    notes = clean_notes(changelog)
    raw = metadata.file.read(MAX_METADATA_BYTES + 1)
    if len(raw) > MAX_METADATA_BYTES or (package.size or 0) > settings.max_package_bytes:
        raise HTTPException(413, "上传文件过大")
    directory = settings.data_dir / "packages"
    directory.mkdir(exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=directory, delete=False) as buffer:
        temporary = Path(buffer.name)
    try:
        with temporary.open("wb") as stream:
            while chunk := package.file.read(1024 * 1024):
                if stream.tell() + len(chunk) > settings.max_package_bytes:
                    raise HTTPException(413, "更新包过大")
                stream.write(chunk)
        fields = verify(raw, temporary, settings)
        check_archive(temporary)
        release = Release(
            **fields, signed_metadata=raw, created_by=user.username, created_at=now, changelog=notes
        )
        db.add(release)
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(409, "版本或签名修订号已存在，不能覆盖") from None
        destination = artifact_path(settings, release)
        try:
            os.link(temporary, destination)
        except FileExistsError:
            verify(raw, destination, settings)
        db.add(
            Audit(
                actor=user.username,
                action="create_release",
                resource=release.id,
                occurred_at=now,
                changes={"version": release.version, "sha256": release.sha256},
            )
        )
        db.commit()
        return release_info(release)
    finally:
        temporary.unlink(missing_ok=True)


def require_draft(release: Release):
    if release.status != "DRAFT":
        raise HTTPException(409, "版本已发布，不能修改或重复发布")


@router.patch("/admin/releases/{release_id}")
def edit(release_id: str, body: Edit, user: Admin, db: DB, now: Now):
    lock_channel(db)
    release = get_release(db, release_id)
    require_draft(release)
    notes = clean_notes(body.changelog)
    db.add(
        Audit(
            actor=user.username,
            action="edit_release",
            resource=release.id,
            occurred_at=now,
            changes={"previous": release.changelog, "new": notes},
        )
    )
    release.changelog = notes
    db.commit()
    return release_info(release)


def scope(db, release, now):
    current = active_release(db)
    if current and (
        current.revision >= release.revision
        or version_tuple(current.version) >= version_tuple(release.version)
    ):
        raise HTTPException(409, "版本和签名修订号均须高于当前发布")
    devices = db.scalars(
        select(Device).where(Device.enabled, current_device()).order_by(Device.device_id)
    )
    # Hash what the admin actually previews, not continually changing heartbeat times.
    snapshot = [release.id, release.changelog, current.id if current else None]
    eligible = []
    incompatible = offline = 0
    for device in devices:
        if compatible(device, release):
            eligible.append(device.device_id)
            status = status_of(device, now)
            offline += int(status != "ONLINE")
        else:
            status = "INCOMPATIBLE"
            incompatible += 1
        snapshot.append((device.device_id, status))
    return {
        "preview_revision": digest(json.dumps(snapshot)),
        "total": len(eligible),
        "offline": offline,
        "incompatible": incompatible,
    }, eligible


@router.post("/admin/releases/{release_id}/preview")
def preview(release_id: str, user: Admin, db: DB, now: Now, request: Request):
    release = get_release(db, release_id)
    require_draft(release)
    verify(release.signed_metadata, None, request.app.state.settings)
    return scope(db, release, now)[0]


@router.post("/admin/releases/{release_id}/publish")
def publish(
    release_id: str,
    body: Publish,
    user: Admin,
    db: DB,
    now: Now,
    request: Request,
    key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")],
):
    channel = lock_channel(db)
    release = get_release(db, release_id)
    existing = db.scalar(select(Policy).where(Policy.idempotency_key == key))
    if existing:
        if (existing.published_by, existing.release_id, existing.preview_revision) != (
            user.username,
            release.id,
            body.preview_revision,
        ):
            raise HTTPException(409, "幂等键已用于其他请求")
        return {**release_info(release, user.username), "status": "ACTIVE"}
    require_draft(release)
    settings = request.app.state.settings
    verify(release.signed_metadata, artifact_path(settings, release), settings)
    preview_result, ids = scope(db, release, now)
    if preview_result["preview_revision"] != body.preview_revision:
        raise HTTPException(409, "发布范围或版本已变化，请重新预览")
    previous = channel.active_id
    if previous:
        get_release(db, previous).status = "SUPERSEDED"
    release.status = "ACTIVE"
    release.published_at = now
    db.add(
        Policy(
            release_id=release.id,
            published_by=user.username,
            idempotency_key=key,
            preview_revision=body.preview_revision,
            initial_count=len(ids),
        )
    )
    db.flush()
    channel.active_id = release.id
    db.add_all(Target(release_id=release.id, device_id=item, included_at=now) for item in ids)
    db.add(
        Audit(
            actor=user.username,
            action="publish",
            resource=release.id,
            occurred_at=now,
            changes={**preview_result, "previous": previous, "revision": release.revision},
        )
    )
    db.commit()
    return release_info(release, user.username)


def applicable(db, device, settings):
    release = active_release(db)
    if not release or not compatible(device, release):
        return None
    try:
        verify_bundle(release.signed_metadata, None, settings.trusted_root)
    except ValueError:
        raise HTTPException(503, "当前发布签名或有效期异常") from None
    return release


@router.get("/updates/check")
def check(device: Machine, db: DB, now: Now, request: Request):
    release = applicable(db, device, request.app.state.settings)
    if not release:
        return {"release_id": None, "metadata": None, "changelog": None}
    if not db.get(Target, (release.id, device.device_id)):
        include_device(db, release, device, now)
        db.commit()
    return {
        "release_id": release.id,
        "metadata": json.loads(release.signed_metadata),
        "changelog": release.changelog,
    }


@router.get("/updates/packages/{artifact_id}")
def download(artifact_id: str, device: Machine, db: DB, request: Request):
    settings = request.app.state.settings
    release = applicable(db, device, settings)
    if not release or release.artifact_id != artifact_id:
        raise HTTPException(404, "未找到适用更新包")
    path = artifact_path(settings, release)
    if not path.is_file() or path.stat().st_size != release.size:
        raise HTTPException(503, "更新包暂不可用")
    db.close()  # Return the connection to the pool before streaming the download.
    return FileResponse(path, filename=artifact_id, media_type="application/zip")
