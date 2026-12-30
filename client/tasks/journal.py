"""Append-only task history. A row doubles as its own durable, account-bound outbox entry."""

import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from contracts.ads_catalog import WORKFLOW_ID
from contracts.tasks import MAX_CONCURRENCY, Step, TaskEvent, TaskStatus

from .. import reporting, storage, workflows
from ..storage import ClientError, Profile
from .sheets import Job

DEFAULT_LIMIT = 2
STEPS = {
    "queue": "等待调度",
    "resources": "等待可用资源",
    "prepare": "校验插件",
    "authorize": "核对授权和环境",
    "open": "启动 Hubstudio 环境",
    "connect": "连接 Automa",
    "execute": "执行预览工作流",
    "verify": "核对表单回传",
    "ads_target": "核对 Ads 账号",
    "ads_business": "填写业务信息",
    "ads_settings": "核对账号设置",
    "ads_billing": "处理账单与开户",
    "ads_verification": "广告客户验证",
    "ads_review": "查询审核状态",
    "ads_api": "Ads API 接入",
    "close": "释放环境",
    "finish": "结束",
}
OUTCOMES = {
    **workflows.OUTCOMES,
    "queued": "排队中",
    "running": "执行中",
    "cancelled": "已取消",
    "completed": "执行完成",
    "paused": "已暂停",
    "reviewing": "审核中",
    "verified": "已通过验证",
    "rejected": "审核未通过",
    "supplement": "需补充资料",
    "api_pending": "API 审核中",
    "api_approved": "API 权限已获批",
    "api_denied": "Explorer 申请未获批",
    "api_test": "仅测试权限",
    "api_disabled": "API 未启用",
}


def get_limit(root: Path) -> int:
    with closing(storage._read(root)) as db:
        row = db.execute("SELECT max_concurrency FROM task_settings WHERE id=1").fetchone()
        return row[0] if row else DEFAULT_LIMIT


def set_limit(root: Path, value: int):
    if type(value) is not int or not 1 <= value <= MAX_CONCURRENCY:
        raise ClientError("并发上限超出范围。")
    with storage.writing(root) as db:
        db.execute("INSERT OR REPLACE INTO task_settings VALUES (1,?)", (value,))


def _append(db, event: TaskEvent):
    updated = db.execute(
        "UPDATE tasks SET latest=?, finished=? WHERE run_id=? AND latest=? AND finished=0 RETURNING owner",
        (event.sequence, int(event.step == "finish"), event.run_id, event.sequence - 1),
    ).fetchone()
    if not updated:
        raise ClientError("任务状态已变化，已停止重复执行。")
    db.execute(
        "INSERT INTO task_events VALUES (?,?,?,?)",
        (event.run_id, event.sequence, event.model_dump_json(), updated[0]),
    )


def _insert(db, profile: Profile, environment: str, event: TaskEvent):
    owner = profile.device_id if profile.token_ref else None
    db.execute(
        "INSERT INTO tasks(run_id,batch_id,row_number,container_code,owner) VALUES (?,?,?,?,?)",
        (event.run_id, event.batch_id, event.row_number, environment, owner),
    )
    _append(db, event)


def enqueue_ads(
    root: Path,
    profile: Profile,
    environment: str,
    version: str,
    *,
    batch_id: str | None = None,
    row_number: int = 1,
) -> TaskEvent:
    # Owned browser sessions may already hold the independent updater lock.
    with storage.writing(root) as db:
        return register_ads(db, profile, environment, version, batch_id or uuid4().hex, row_number)


def register_ads(
    db: sqlite3.Connection,
    profile: Profile,
    environment: str,
    version: str,
    batch_id: str,
    row: int,
    *,
    provisioning: bool = False,
) -> TaskEvent:
    """Use the caller's transaction to admit the checkpoint and event atomically."""
    if not (provisioning and environment == "") and not re.fullmatch(r"[0-9]{1,32}", environment):
        raise ClientError("请选择有效的浏览器环境。")
    event = TaskEvent(
        run_id=uuid4().hex,
        batch_id=batch_id,
        row_number=row,
        workflow_id=WORKFLOW_ID,
        version=version,
        sequence=1,
        occurred_at=datetime.now(UTC),
        step="queue",
        status="queued",
    )
    _insert(db, profile, environment, event)
    return event


def enqueue(root: Path, jobs: list[Job], profile: Profile) -> list[TaskEvent]:
    batch = uuid4().hex
    events = []
    with storage.operation(root), storage.writing(root) as db:
        for job in jobs:
            request = job.request
            request.validate()
            event = TaskEvent(
                run_id=request.run_id,
                batch_id=batch,
                row_number=job.row_number,
                workflow_id=request.workflow_id,
                version=workflows.FLOW_VERSION,
                sequence=1,
                occurred_at=datetime.now(UTC),
                step="queue",
                status="queued",
            )
            _insert(db, profile, request.code, event)
            events.append(event)
    return events


def advance(previous: TaskEvent, step: Step, status: TaskStatus, **result) -> TaskEvent:
    return TaskEvent(
        run_id=previous.run_id,
        batch_id=previous.batch_id,
        row_number=previous.row_number,
        workflow_id=previous.workflow_id,
        version=previous.version,
        sequence=previous.sequence + 1,
        occurred_at=datetime.now(UTC),
        step=step,
        status=status,
        **result,
    )


def save(root: Path, event: TaskEvent, *, connection: sqlite3.Connection | None = None) -> None:
    if connection is not None:
        _append(connection, event)
        return
    with storage.writing(root) as db:
        _append(db, event)


def recover(root: Path):
    """Called under app.lock only, before admitting work. Never reconstruct or replay inputs."""
    held = storage.holds(root)
    with storage.writing(root) as db:
        db.execute("UPDATE ads_step_log SET outcome='interrupted' WHERE outcome='running'")
        # A restart must never auto-run an encrypted Ads checkpoint. A row still
        # waiting in the queue has not opened a browser or performed an action.
        db.execute(
            """UPDATE ads_runs SET
                   stage=CASE status WHEN 'queued' THEN 'queue' ELSE stage END,
                   status=CASE status WHEN 'queued' THEN 'paused' ELSE 'unknown' END,
                   message=CASE status WHEN 'queued' THEN '上次中断，尚未启动，请从原任务继续。'
                           ELSE '上次执行中断，请核对原环境后从原任务继续。' END,
                   updated=? WHERE status IN ('running','queued')""",
            (datetime.now(UTC).isoformat(),),
        )
        rows = db.execute(
            """SELECT e.body,t.container_code FROM tasks t JOIN task_events e
               ON e.run_id=t.run_id AND e.sequence=t.latest WHERE NOT t.finished"""
        ).fetchall()
        for body, code in rows:
            last = TaskEvent.model_validate_json(body)
            queued = last.status == "queued"
            ads = last.workflow_id == WORKFLOW_ID
            check = not queued and (ads or code in held)
            interrupted = "paused" if ads else "cancelled"
            final = advance(
                last,
                "finish",
                interrupted if queued else "unknown",
                error_code="INTERRUPTED",
                failed_step=last.step,
                needs_check=check,
            )
            _append(db, final)
            db.execute(
                "UPDATE workflow_runs SET outcome='unknown',needs_check=? WHERE run_id=? AND outcome='running'",
                (int(check), last.run_id),
            )


def batches(root: Path, *, ads_owner: str | None = None):
    with closing(storage._read(root)) as db:
        return db.execute(
            """SELECT t.batch_id,count(*) AS total,min(t.rowid) AS start,e.body
               FROM tasks t JOIN task_events e ON e.run_id=t.run_id AND e.sequence=1
               WHERE :owner IS NULL OR (t.owner=:owner AND json_extract(e.body, '$.workflow_id')=:flow)
               GROUP BY t.batch_id ORDER BY start DESC""",
            {"owner": ads_owner, "flow": WORKFLOW_ID},
        ).fetchall()


def latest(root: Path, batch_id: str, *, ads_owner: str | None = None):
    with closing(storage._read(root)) as db:
        return [
            (row["container_code"], TaskEvent.model_validate_json(row["body"]))
            for row in db.execute(
                """SELECT t.container_code,e.body FROM tasks t JOIN task_events e
                   ON e.run_id=t.run_id AND e.sequence=t.latest
                   WHERE t.batch_id=:batch
                     AND (:owner IS NULL OR (t.owner=:owner AND json_extract(e.body, '$.workflow_id')=:flow))
                   ORDER BY t.row_number""",
                {"batch": batch_id, "owner": ads_owner, "flow": WORKFLOW_ID},
            )
        ]


def timeline(root: Path, run_id: str, *, ads_owner: str | None = None):
    with closing(storage._read(root)) as db:
        return [
            (TaskEvent.model_validate_json(row["body"]), row["receipt"])
            for row in db.execute(
                """SELECT body,CASE WHEN owner IS NULL THEN '仅本机'
                      WHEN pending_device IS NULL THEN '已上报'
                      WHEN run_id IN (SELECT run_id FROM task_conflicts) THEN '上报冲突'
                      ELSE '待上报' END AS receipt
                   FROM task_events JOIN tasks USING(run_id) WHERE run_id=:run
                     AND (:owner IS NULL OR (owner=:owner AND json_extract(body, '$.workflow_id')=:flow))
                   ORDER BY sequence""",
                {"run": run_id, "owner": ads_owner, "flow": WORKFLOW_ID},
            )
        ]


def pending(root: Path, profile: Profile) -> int:
    if not profile.token_ref:
        return 0
    with closing(storage._read(root)) as db:
        return db.execute(
            "SELECT COUNT(*) FROM task_events WHERE pending_device=?", (profile.device_id,)
        ).fetchone()[0]


def conflicts(root: Path, profile: Profile) -> int:
    if not profile.token_ref:
        return 0
    with closing(storage._read(root)) as db:
        return db.execute(
            "SELECT COUNT(*) FROM task_conflicts JOIN tasks USING(run_id) WHERE owner=?",
            (profile.device_id,),
        ).fetchone()[0]


def _pending_rows(root: Path, device_id: str, *, legacy: bool = False):
    # An older server rejects an entire mixed batch. Leave the API runs intact
    # and read past them even if they alone fill the first 100 pending rows.
    compatible = (
        """
        AND run_id NOT IN (
            SELECT run_id FROM task_events WHERE pending_device=:device AND (
              json_extract(body, '$.step')='ads_api'
              OR json_extract(body, '$.failed_step')='ads_api'
              OR json_extract(body, '$.status') GLOB 'api_*'
            )
        )
    """
        if legacy
        else ""
    )
    with closing(storage._read(root)) as db:
        return db.execute(
            f"""SELECT run_id,sequence,body FROM task_events WHERE pending_device=:device
                AND run_id NOT IN (SELECT run_id FROM task_conflicts)
                {compatible} ORDER BY rowid LIMIT 100""",
            {"device": device_id},
        ).fetchall()


def flush(root: Path, profile: Profile) -> int:
    """Advance an acknowledged prefix. Isolate conflicting runs without dropping local history."""
    if not profile.token_ref:
        return 0
    rows = _pending_rows(root, profile.device_id)
    if not rows:
        return 0
    legacy = False
    while True:
        events = [TaskEvent.model_validate_json(row["body"]).model_dump(mode="json") for row in rows]
        try:
            reporting.task_events(profile, events)
            break
        except reporting.TaskSchemaError:
            if legacy or not any(
                e["step"] == "ads_api" or e["failed_step"] == "ads_api" or e["status"].startswith("api_")
                for e in events
            ):
                raise
            legacy = True
            rows = _pending_rows(root, profile.device_id, legacy=True)
            if not rows:
                raise
        except reporting.TaskConflict:
            # The server commits atomically. Halving the prefix avoids blocking
            # unrelated runs behind one permanent conflict after a restore.
            if len(events) == 1:
                with storage.writing(root) as db:
                    db.execute("INSERT OR IGNORE INTO task_conflicts VALUES (?)", (rows[0]["run_id"],))
                raise
            rows = rows[: len(rows) // 2]
    with storage.writing(root) as db:
        db.executemany(
            "UPDATE task_events SET pending_device=NULL WHERE run_id=? AND sequence=? AND pending_device=?",
            [(row["run_id"], row["sequence"], profile.device_id) for row in rows],
        )
    return len(events)
