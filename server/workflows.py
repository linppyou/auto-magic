"""Admin-only Automa publication and immutable definitions for enrolled devices."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from contracts.ads_catalog import EDITABLE_SCHEMA, WORKFLOW_ID, graph_digest, normalize_graph
from contracts.release import version_tuple

from .auth import DB, Admin, Machine, Now
from .catalog import Pagination
from .db import utc
from .models import Audit, Member, WorkflowHead, WorkflowVersion

router = APIRouter()


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(strict=True, ge=0, le=2**53 - 1)


class Publication(Activation):
    version: str = Field(max_length=32)
    graph: dict


def _info(item: WorkflowVersion) -> dict:
    return {
        "workflow_id": item.workflow_id,
        "version": item.version,
        "digest": item.digest,
        "published_at": utc(item.published_at),
    }


def _find(db: DB, version: str) -> WorkflowVersion:
    try:
        version_tuple(version)
    except ValueError:
        raise HTTPException(404, "工作流版本不存在") from None
    item = db.get(WorkflowVersion, (WORKFLOW_ID, version))
    if not item:
        raise HTTPException(404, "工作流版本不存在")
    return item


def _lock_head(db: DB) -> WorkflowHead:
    # Serialize the initial publish and any competing activations on both databases.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(
            update(WorkflowHead)
            .where(WorkflowHead.workflow_id == WORKFLOW_ID)
            .values(revision=WorkflowHead.revision)
        )
    return db.get(WorkflowHead, WORKFLOW_ID, with_for_update=True)


def _activate(
    db: DB,
    head: WorkflowHead,
    item: WorkflowVersion,
    user: Admin,
    now: Now,
    expected_revision: int,
    action: str,
):
    # A retried request may already be active. Never revive an older publication on retry.
    if head.version != item.version:
        if head.revision != expected_revision:
            raise HTTPException(409, "默认版本已变化，请刷新后重新核对")
        previous = head.version
        head.version = item.version
        head.revision += 1
        db.add(
            Audit(
                actor=user.username,
                action=action,
                resource=WORKFLOW_ID,
                occurred_at=now,
                changes={
                    "version": item.version,
                    "digest": item.digest,
                    "previous": previous,
                    "revision": head.revision,
                },
            )
        )
        db.commit()
    return {**_info(item), "revision": head.revision}


@router.get("/admin/workflows")
def versions(user: Admin, db: DB, pagination: Pagination):
    head = db.get(WorkflowHead, WORKFLOW_ID)
    statement = (
        select(WorkflowVersion)
        .where(WorkflowVersion.workflow_id == WORKFLOW_ID)
        .order_by(WorkflowVersion.published_at.desc(), WorkflowVersion.version.desc())
    )
    page = pagination.read(db, statement, lambda w: {**_info(w), "published_by": w.published_by})
    return {**page, "current_version": head.version, "revision": head.revision}


@router.post(f"/admin/workflows/{WORKFLOW_ID}/publish")
def publish(body: Publication, user: Admin, db: DB, now: Now):
    try:
        version_tuple(body.version)
        graph = normalize_graph(body.graph)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    digest = graph_digest(graph)
    head = _lock_head(db)
    item = db.get(WorkflowVersion, (WORKFLOW_ID, body.version))
    if item:
        if item.digest != digest or head.version != item.version:
            raise HTTPException(409, "该版本已发布，请使用新版本号或选择已有版本")
    else:
        item = WorkflowVersion(
            workflow_id=WORKFLOW_ID,
            version=body.version,
            graph=graph,
            digest=digest,
            published_by=user.username,
            published_at=now,
        )
        db.add(item)
        db.flush()
    return _activate(db, head, item, user, now, body.expected_revision, "publish_workflow")


@router.post(f"/admin/workflows/{WORKFLOW_ID}/{{version}}/activate")
def activate(version: str, body: Activation, user: Admin, db: DB, now: Now):
    head = _lock_head(db)
    item = _find(db, version)
    return _activate(db, head, item, user, now, body.expected_revision, "activate_workflow")


def _legacy_default(db: DB) -> WorkflowVersion | None:
    # Use activation order so an administrator's rollback remains the legacy default.
    return db.scalar(
        select(WorkflowVersion)
        .join(Audit, Audit.changes["version"].as_string() == WorkflowVersion.version)
        .where(
            Audit.resource == WORKFLOW_ID,
            Audit.action.in_(("publish_workflow", "activate_workflow")),
            WorkflowVersion.workflow_id == WORKFLOW_ID,
            WorkflowVersion.graph["schemaVersion"].as_integer().is_(None),
        )
        .order_by(Audit.id.desc())
        .limit(1)
    )


@router.get("/workflows/catalog")
def catalog(
    device: Machine, db: DB, schema_version: Annotated[int, Query(ge=1, le=EDITABLE_SCHEMA)] = 1
):
    head = db.get(WorkflowHead, WORKFLOW_ID)
    active = _find(db, head.version) if head.version else None
    if active and active.graph.get("schemaVersion", 1) > schema_version:
        active = _legacy_default(db)
    return {
        "username": device.member,
        "role": db.get(Member, device.member).role,
        "revision": head.revision,
        "items": [_info(active)] if active else [],
    }


@router.get(f"/workflows/{WORKFLOW_ID}/{{version}}")
def definition(version: str, device: Machine, db: DB):
    item = _find(db, version)
    if graph_digest(item.graph) != item.digest:
        raise HTTPException(503, "工作流内容校验失败，请联系管理员")
    return {**_info(item), "graph": item.graph}
