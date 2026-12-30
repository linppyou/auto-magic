"""Publish signed Automa packages and serve compatible versions to devices."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from fastapi import APIRouter, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from contracts.plugin_manifest import plugin_manifest
from contracts.plugin_release import (
    MAX_METADATA_BYTES,
    MAX_PACKAGE_BYTES,
    PLUGIN_ID,
    compatible,
    validate_plugin_archive,
    verify_plugin_bundle,
)
from contracts.release import version_tuple

from .auth import DB, Admin, Machine, Now
from .catalog import Pagination
from .db import Settings, utc
from .models import Audit, PluginHead, PluginRelease
from .releases import clean_notes

router = APIRouter()
ADMIN_PATH = f"/admin/plugins/{PLUGIN_ID}/releases"
DEVICE_PATH = f"/plugins/{PLUGIN_ID}"
ClientVersion = Annotated[str, Query(max_length=32)]
Protocol = Annotated[int, Query(ge=1, lt=2**31)]


def _path(settings: Settings, release: PluginRelease) -> Path:
    return settings.data_dir / "plugin-packages" / release.sha256


def _info(item: PluginRelease) -> dict:
    return {
        "plugin": item.plugin,
        "version": item.version,
        "revision": item.revision,
        "protocol": item.protocol,
        "min_client": item.min_client,
        "max_client": item.max_client,
        "size": item.size,
        "sha256": item.sha256,
        "changelog": item.changelog,
        "published_by": item.published_by,
        "published_at": utc(item.published_at),
    }


def _releases():
    return select(PluginRelease).where(PluginRelease.plugin == PLUGIN_ID)


def _head(db: DB) -> PluginHead:
    if db.get_bind().dialect.name == "sqlite":
        db.execute(
            update(PluginHead).where(PluginHead.plugin == PLUGIN_ID).values(revision=PluginHead.revision)
        )
    return db.get(PluginHead, PLUGIN_ID, with_for_update=True)


def _upload_info(metadata: bytes, temporary: Path, settings: Settings) -> dict:
    if not settings.trusted_root.is_file():
        raise HTTPException(503, "服务端未配置信任根")
    try:
        fields = verify_plugin_bundle(metadata, temporary, settings.trusted_root)
        with ZipFile(temporary) as archive:
            validate_plugin_archive(archive)
            plugin_manifest(archive, fields["version"])
        return fields
    except (ValueError, BadZipFile, CompressionError):
        raise HTTPException(422, "插件签名、有效期、版本策略或压缩包校验失败") from None


def _store_archive(temporary: Path, release: PluginRelease, settings: Settings) -> None:
    destination = _path(settings, release)
    try:
        os.link(temporary, destination)
    except FileExistsError:
        _upload_info(release.signed_metadata, destination, settings)


@router.get(ADMIN_PATH)
def history(user: Admin, db: DB, pagination: Pagination):
    return pagination.read(db, _releases().order_by(PluginRelease.revision.desc()), _info)


@router.post(ADMIN_PATH)
def publish(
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
    limit = min(settings.max_package_bytes, MAX_PACKAGE_BYTES)
    raw = metadata.file.read(MAX_METADATA_BYTES + 1)
    if len(raw) > MAX_METADATA_BYTES or (package.size or 0) > limit:
        raise HTTPException(413, "插件上传文件过大")
    directory = settings.data_dir / "plugin-packages"
    directory.mkdir(exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=directory, delete=False) as buffer:
        temporary = Path(buffer.name)
    try:
        with temporary.open("wb") as stream:
            while chunk := package.file.read(1024 * 1024):
                if stream.tell() + len(chunk) > limit:
                    raise HTTPException(413, "插件包过大")
                stream.write(chunk)
        fields = _upload_info(raw, temporary, settings)
        head = _head(db)
        existing = db.get(PluginRelease, (PLUGIN_ID, fields["version"]))
        if existing:
            if existing.signed_metadata == raw and existing.changelog == notes:
                _store_archive(temporary, existing, settings)
                return _info(existing)
            raise HTTPException(409, "插件版本已发布，不能覆盖")
        latest = db.scalar(_releases().where(PluginRelease.revision == head.revision))
        if fields["revision"] <= head.revision or (
            latest and version_tuple(fields["version"]) <= version_tuple(latest.version)
        ):
            raise HTTPException(409, "插件的版本和签名修订号均须高于当前发布")
        release = PluginRelease(
            **fields, signed_metadata=raw, changelog=notes, published_by=user.username, published_at=now
        )
        db.add(release)
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(409, "插件版本或签名修订号冲突") from None
        _store_archive(temporary, release, settings)
        head.revision = release.revision
        db.add(
            Audit(
                actor=user.username,
                action="publish_plugin",
                resource=PLUGIN_ID,
                occurred_at=now,
                changes=fields,
            )
        )
        db.commit()
        return _info(release)
    finally:
        temporary.unlink(missing_ok=True)


def _selection(client_version: str, release_protocol: int, release: PluginRelease) -> bool:
    return compatible(
        {
            "min_client": release.min_client,
            "max_client": release.max_client,
            "protocol": release.protocol,
        },
        client_version,
        release_protocol,
    )


def _verified(release: PluginRelease, settings: Settings) -> dict:
    try:
        fields = verify_plugin_bundle(release.signed_metadata, None, settings.trusted_root)
        if any(getattr(release, key) != value for key, value in fields.items()):
            raise ValueError
    except ValueError:
        raise HTTPException(503, "插件发布签名、有效期或版本记录异常") from None
    return json.loads(release.signed_metadata)


def _validate_client(client_version: str) -> None:
    try:
        version_tuple(client_version)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get(DEVICE_PATH + "/check")
def check(device: Machine, db: DB, request: Request, client_version: ClientVersion, protocol: Protocol):
    _validate_client(client_version)
    releases = db.scalars(
        _releases().where(PluginRelease.protocol == protocol).order_by(PluginRelease.revision.desc())
    )
    for release in releases:
        if _selection(client_version, protocol, release):
            return {
                "metadata": _verified(release, request.app.state.settings),
                "changelog": release.changelog,
            }
    return {"metadata": None, "changelog": None}


@router.get(DEVICE_PATH + "/packages/{artifact_id}")
def download(
    artifact_id: str,
    device: Machine,
    db: DB,
    request: Request,
    client_version: ClientVersion,
    protocol: Protocol,
):
    _validate_client(client_version)
    release = db.scalar(_releases().where(PluginRelease.artifact_id == artifact_id))
    if not release or not _selection(client_version, protocol, release):
        raise HTTPException(404, "未找到适用的插件包")
    settings = request.app.state.settings
    _verified(release, settings)
    path = _path(settings, release)
    if not path.is_file() or path.stat().st_size != release.size:
        raise HTTPException(503, "插件包暂不可用")
    db.close()
    return FileResponse(path, filename=artifact_id, media_type="application/zip")
