"""The single stable channel and the device population eligible for a build."""

from datetime import datetime, timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Query
from sqlalchemy import func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from contracts.release import version_tuple

from .db import utc
from .models import Channel, Device, Installation, Release, Target

ONLINE_WINDOW = timedelta(seconds=45)


class Page:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1, le=2**31 - 1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        self.number = page
        self.size = page_size

    def read(self, db: Session, statement, serialize):
        total = db.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
        rows = db.execute(statement.limit(self.size).offset((self.number - 1) * self.size))
        return {
            "items": [serialize(*row) for row in rows],
            "total": total,
            "page": self.number,
            "page_size": self.size,
        }


Pagination = Annotated[Page, Depends()]


def compatible(device: Device, release: Release) -> bool:
    return (
        device.enabled
        and device.platform == release.platform
        and device.arch == release.arch
        and release.db_schema == 1
        and release.revision >= device.last_policy_revision
        and version_tuple(device.updater_version) >= version_tuple(release.min_updater)
        and version_tuple(device.app_version or device.registered_version)
        <= version_tuple(release.version)
    )


def current_device():
    """Apply before permissions, search, counts or paging. Never fall back to a stale account."""
    return or_(
        Device.installation_id.is_(None),
        Device.device_id.in_(select(Installation.current_device_id)),
    )


def status_of(device: Device, now: datetime) -> str:
    if device.signed_out:
        return "OFFLINE"
    last = utc(device.last_seen_at)
    if last is None:
        return "NEVER"
    return "ONLINE" if last >= now - ONLINE_WINDOW else "OFFLINE"


def get_release(db: Session, release_id: str) -> Release:
    if len(release_id) != 36 or not release_id.isprintable():
        raise HTTPException(404, "版本不存在")
    release = db.get(Release, release_id)
    if not release:
        raise HTTPException(404, "版本不存在")
    return release


def active_release(db: Session) -> Release | None:
    return db.scalar(
        select(Release).join(Channel, Channel.active_id == Release.id).where(Channel.name == "stable")
    )


def lock_channel(db: Session):
    # Serialize changes to the baseline, including the first publication when
    # there is no existing release row to lock. SQLite ignores FOR UPDATE.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(Channel).where(Channel.name == "stable").values(active_id=Channel.active_id))
    return db.get(Channel, "stable", with_for_update=True)


def insert_once(db: Session, model, **values) -> bool:
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    stmt = insert(model).values(**values).on_conflict_do_nothing().returning(literal(1))
    return db.scalar(stmt) == 1


def include_device(db: Session, release: Release, device: Device, now: datetime):
    insert_once(db, Target, release_id=release.id, device_id=device.device_id, included_at=now)
