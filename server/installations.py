"""Separate the computer shown in the dashboard from account-specific device credentials."""

import secrets

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import digest
from .catalog import lock_channel
from .models import Audit, Device, Installation


def revoke_session(device: Device):
    device.signed_out = True
    device.token_digest = "revoked:" + secrets.token_hex(28)


def select_installation(db: Session, device: Device, installation_key: str | None) -> str | None:
    """Called under the channel lock and only with an authenticated account/device.

    Never accept the public dashboard UUID as proof of a shared installation.
    Existing legacy sessions can attach on their first authenticated heartbeat.
    """
    fingerprint = digest("installation:" + installation_key) if installation_key else None
    station = db.get(Installation, device.installation_id) if device.installation_id else None
    if station:
        if fingerprint and station.key_digest and fingerprint != station.key_digest:
            raise HTTPException(409, "设备的安装标识不匹配")
        if not fingerprint and station.key_digest and station.current_device_id != device.device_id:
            raise HTTPException(409, "请使用新版客户端登录此设备")
        if fingerprint and not station.key_digest:
            if db.scalar(select(Installation.id).where(Installation.key_digest == fingerprint)):
                raise HTTPException(409, "此安装标识已关联其他设备")
            station.key_digest = fingerprint
    elif fingerprint:
        station = db.scalar(select(Installation).where(Installation.key_digest == fingerprint))
        if not station:
            station = Installation(
                id=device.device_id, key_digest=fingerprint, current_device_id=device.device_id
            )
            db.add(station)
        device.installation_id = station.id
    else:
        return None

    if station.current_device_id == device.device_id:
        return None
    previous = db.get(Device, station.current_device_id, with_for_update=True)
    if not previous or not previous.enabled:
        raise HTTPException(403, "当前安装已被停用")
    if not previous.signed_out:
        raise HTTPException(409, "请先退出本机已登录账号")
    station.current_device_id = device.device_id
    return previous.member


def attach_legacy_session(db: Session, device: Device, key: str | None) -> str | None:
    """Upgrade an active session on first heartbeat or immediate logout."""
    if not key:
        return None
    station = db.get(Installation, device.installation_id) if device.installation_id else None
    if station and station.key_digest:
        if station.key_digest != digest("installation:" + key):
            raise HTTPException(409, "设备的安装标识不匹配")
        return None
    presented = device.token_digest
    lock_channel(db)
    db.refresh(device, with_for_update=True)
    if device.signed_out or not device.enabled or device.token_digest != presented:
        raise HTTPException(401, "设备凭据无效")
    if station:
        db.refresh(station)
    previous_member = select_installation(db, device, key)
    db.flush()
    return previous_member


def link_legacy(db: Session, current_id: str, old_ids: list[str], now):
    """Administrative migration for IDs verified against one pre-1.0.7 SQLite profile."""
    lock_channel(db)
    current = db.get(Device, current_id, with_for_update=True)
    if not current or not current.enabled or current_id in old_ids:
        raise ValueError("当前设备不存在、已停用或与待合并记录重复")
    previous = [db.get(Device, i, with_for_update=True) for i in set(old_ids)]
    if not previous or not all(p and p.enabled and p.signed_out for p in previous):
        raise ValueError("只允许合并已明确退出的旧记录")
    canonical = current.installation_id or current.device_id
    if any(p.installation_id not in (None, canonical) for p in previous):
        raise ValueError("不能将其他安装的记录合并到本机")
    if current.installation_id:
        station = db.get(Installation, canonical)
        if not station or station.current_device_id != current.device_id:
            raise ValueError("当前设备已切换，请重新核对")
    else:
        db.add(Installation(id=canonical, current_device_id=current.device_id))
        current.installation_id = canonical
    for device in previous:
        device.installation_id = canonical
    db.add(
        Audit(
            actor="cli",
            action="link_legacy",
            resource=canonical,
            occurred_at=now,
            changes={"previous": sorted(set(old_ids))},
        )
    )
