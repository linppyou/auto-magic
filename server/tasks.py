"""Append-only client reports. This API cannot enqueue or control any task."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import and_, func, or_, select, tuple_, update
from sqlalchemy.exc import IntegrityError

from contracts.tasks import TaskEvent, TaskId, TaskReport, TaskStatus

from .auth import DB, Machine, Now, User
from .catalog import Pagination, status_of
from .db import utc
from .models import Audit, Device, ReportedEvent, TaskRun

router = APIRouter()
STALL_WINDOW = timedelta(minutes=3)


class Conflict(Exception):
    """Reject the entire batch without exposing another device or any payload."""

    def __init__(self, event: TaskEvent):
        self.event = event


def _lock_sender(db, device):
    # Serialize uploads per sender and recheck the credential after waiting. SQLite
    # has no FOR UPDATE, so take its writer lock before reading stored sequences.
    valid = and_(
        Device.device_id == device.device_id,
        Device.token_digest == device.token_digest,
        Device.enabled,
        ~Device.signed_out,
    )
    if db.get_bind().dialect.name == "sqlite":
        stmt = update(Device).where(valid).values(activity=Device.activity).returning(Device.device_id)
    else:
        stmt = select(Device.device_id).where(valid).with_for_update()
    if not db.scalar(stmt):
        raise HTTPException(401, "设备凭据无效")


def _merge(run: TaskRun, device_id: str, event: TaskEvent, now):
    if (
        run.device_id != device_id
        or run.batch_id != event.batch_id
        or run.row_number != event.row_number
        or run.workflow_id != event.workflow_id
        or run.version != event.version
    ):
        raise Conflict(event)
    if event.sequence == 1:
        run.started_at = utc(event.occurred_at)
    # A delayed event may fill a gap, but cannot reopen or replace a finished task.
    if event.sequence > run.latest_sequence:
        if run.status not in ("running", "queued"):
            raise Conflict(event)
        run.latest_sequence = event.sequence
        run.status = event.status
        run.received_at = now
    elif event.step == "finish":
        raise Conflict(event)


def _append(db, device_id: str, events: list[TaskEvent], now) -> bool:
    keys = [(e.run_id, e.sequence) for e in events]
    runs = {
        r.run_id: r
        for r in db.scalars(select(TaskRun).where(TaskRun.run_id.in_({e.run_id for e in events})))
    }
    stored = select(ReportedEvent).where(tuple_(ReportedEvent.run_id, ReportedEvent.sequence).in_(keys))
    seen = {(e.run_id, e.sequence): e.payload for e in db.scalars(stored)}
    pending = []
    for e in sorted(events, key=lambda item: (item.run_id, item.sequence)):
        key = e.run_id, e.sequence
        payload = e.model_dump(mode="json")
        run = runs.get(e.run_id)
        if key in seen:
            if run.device_id != device_id or seen[key] != payload:
                raise Conflict(e)
            continue
        if run is None:
            run = runs[e.run_id] = TaskRun(
                device_id=device_id,
                run_id=e.run_id,
                batch_id=e.batch_id,
                row_number=e.row_number,
                workflow_id=e.workflow_id,
                version=e.version,
                started_at=utc(e.occurred_at) if e.sequence == 1 else None,
                latest_sequence=e.sequence,
                status=e.status,
                received_at=now,
            )
            db.add(run)
        else:
            _merge(run, device_id, e, now)
        seen[key] = payload
        pending.append(
            ReportedEvent(run_id=e.run_id, sequence=e.sequence, payload=payload, received_at=now)
        )

    # A competing device can try to claim the same new run_id concurrently.
    # The primary key arbitrates ownership before writing any of its events.
    db.flush()
    db.add_all(pending)
    return bool(pending)


@router.post("/ingest/task-events")
def task_events(body: TaskReport, device: Machine, db: DB, now: Now, request: Request):
    device_id = device.device_id
    if str(body.device_id) != device_id:
        raise HTTPException(403, "设备身份不匹配")
    _lock_sender(db, device)
    try:
        changed = _append(db, device_id, body.events, now)
        db.commit()
    except (Conflict, IntegrityError) as exc:
        db.rollback()
        event = exc.event if isinstance(exc, Conflict) else None
        db.add(
            Audit(
                actor=device_id,
                action="task_event_conflict",
                resource=event.run_id if event else device_id,
                occurred_at=now,
                changes={"sequence": event.sequence} if event else {},
            )
        )
        db.commit()
        raise HTTPException(409, "任务身份、事件序号或终态冲突，整批未写入") from None
    if changed:
        request.app.state.presence.changed(device.member)
    return {"accepted": len(body.events)}


def _visible_tasks(user, now):
    # Sessions rotate and installations can switch accounts. Always join the
    # original sender, even when another member currently uses that installation.
    stale = and_(TaskRun.status == "running", TaskRun.received_at < now - STALL_WINDOW)
    stmt = (
        select(TaskRun, Device, ReportedEvent.payload, stale)
        .select_from(TaskRun)
        .join(Device, TaskRun.device_id == Device.device_id)
        .join(
            ReportedEvent,
            and_(
                ReportedEvent.run_id == TaskRun.run_id, ReportedEvent.sequence == TaskRun.latest_sequence
            ),
        )
    )
    if user.role != "admin":
        stmt = stmt.where(Device.member == user.username)
    return stmt, stale


def _summary(now, run, device, payload, stalled):
    return {
        **payload,
        "alias": device.alias,
        "member": device.member,
        "device_id": device.installation_id or device.device_id,
        "device_status": status_of(device, now) if device.enabled else "OFFLINE",
        "started_at": utc(run.started_at),
        "received_at": utc(run.received_at),
        "stalled": stalled,
    }


@router.get("/dashboard/tasks")
def tasks(
    user: User,
    db: DB,
    now: Now,
    pagination: Pagination,
    device_id: UUID | None = None,
    batch_id: TaskId | None = None,
    status: TaskStatus | None = None,
    stalled: bool | None = None,
    q: Annotated[str | None, Query(max_length=100, pattern=r"^[^\p{Cc}]*$")] = None,
):
    stmt, stale = _visible_tasks(user, now)
    if device_id:
        stmt = stmt.where(func.coalesce(Device.installation_id, Device.device_id) == str(device_id))
    if batch_id:
        stmt = stmt.where(TaskRun.batch_id == batch_id)
    if status:
        stmt = stmt.where(TaskRun.status == status)
    if stalled is not None:
        stmt = stmt.where(stale if stalled else ~stale)
    if q:
        stmt = stmt.where(
            or_(
                Device.alias.icontains(q, autoescape=True),
                Device.member.icontains(q, autoescape=True),
                TaskRun.run_id.startswith(q.lower(), autoescape=True),
                TaskRun.batch_id.startswith(q.lower(), autoescape=True),
            )
        )
    stmt = stmt.order_by(
        TaskRun.received_at.desc(), TaskRun.batch_id, TaskRun.row_number, TaskRun.run_id
    )
    return pagination.read(db, stmt, lambda *row: _summary(now, *row))


@router.get("/dashboard/tasks/{run_id}")
def task_detail(run_id: TaskId, user: User, db: DB, now: Now):
    stmt, _ = _visible_tasks(user, now)
    row = db.execute(stmt.where(TaskRun.run_id == run_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "任务不存在")
    result = _summary(now, *row)
    history = (
        select(ReportedEvent)
        .where(ReportedEvent.run_id == run_id, ReportedEvent.sequence <= result["sequence"])
        .order_by(ReportedEvent.sequence)
    )
    result["events"] = [{**e.payload, "received_at": utc(e.received_at)} for e in db.scalars(history)]
    return result
