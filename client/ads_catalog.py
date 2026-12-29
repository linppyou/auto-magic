"""Device-scoped Ads definitions. No task data or role grants in the published graph."""

import json
from contextlib import closing
from pathlib import Path

import httpx

from contracts.ads_catalog import EDITABLE_SCHEMA, WORKFLOW_ID, graph_digest, normalize_graph
from contracts.release import version_tuple

from . import reporting, storage
from .storage import ClientError, Profile

_capability_synced: set[tuple[Path, str]] = set()


def cached(root: Path) -> dict:
    profile = storage.profile(root)
    with closing(storage._read(root)) as db:
        row = db.execute(
            """SELECT c.revision,c.role,c.version,v.digest FROM ads_catalog c LEFT JOIN ads_versions v
               ON c.owner=v.owner AND c.version=v.version WHERE c.owner=?""",
            (profile.device_id,),
        ).fetchone()
    if not profile.token_ref or not row:
        return {"revision": 0, "role": "member", "username": profile.member, "items": []}
    items = []
    if row["digest"]:
        items.append(dict(workflow_id=WORKFLOW_ID, version=row["version"], digest=row["digest"]))
    return dict(revision=row["revision"], role=row["role"], username=profile.member, items=items)


def _get(profile: Profile, path: str) -> dict:
    if not profile.member or not profile.token_ref:
        raise ClientError("请登录总控后同步工作流。")
    try:
        response = httpx.get(
            f"{reporting.origin(profile.server_url)}/api/v1/workflows/{path}",
            params={"schema_version": EDITABLE_SCHEMA} if path == "catalog" else None,
            headers={"Authorization": "Bearer " + reporting.credentials(profile)},
            trust_env=False,
            timeout=10,
        )
        response.raise_for_status()
        value = response.json()
        if isinstance(value, dict):
            return value
    except (httpx.HTTPError, ValueError):
        pass
    raise ClientError("工作流同步失败，请核对总控连接、登录和版本。")


def _validate(item: dict, graph: dict) -> dict:
    try:
        version_tuple(item["version"])
        graph = normalize_graph(graph)
        if item["workflow_id"] == WORKFLOW_ID and graph_digest(graph) == item["digest"]:
            return graph
    except (TypeError, KeyError, AttributeError, ValueError):
        pass
    raise ClientError("工作流内容或版本校验失败。")


def _fetch(profile: Profile, item: dict) -> dict:
    try:
        version_tuple(item["version"])
        response = _get(profile, WORKFLOW_ID + "/" + item["version"])
        if all(item[k] == response[k] for k in ("workflow_id", "version", "digest")):
            return _validate(item, response["graph"])
    except (KeyError, ValueError, AttributeError, TypeError):
        pass
    raise ClientError("无法核实指定的开户流程版本。")


def sync(root: Path, *, revision: int | None = None) -> dict:
    profile = storage.profile(root)
    # The same head revision can yield a different default after a client upgrades.
    key = (root.resolve(), profile.device_id)
    if revision is not None and key in _capability_synced:
        with closing(storage._read(root)) as db:
            row = db.execute(
                "SELECT revision FROM ads_catalog WHERE owner=?", (profile.device_id,)
            ).fetchone()
        if row and row["revision"] == revision:
            return {}
    data = _get(profile, "catalog")
    if (
        data.get("username") != profile.member
        or data.get("role") not in ("admin", "member")
        or type(data.get("revision")) is not int
        or not isinstance(data.get("items"), list)
        or len(data["items"]) > 1
    ):
        raise ClientError("工作流目录与当前登录身份不匹配。")
    entries = [(item, _fetch(profile, item)) for item in data["items"]]
    if storage.profile(root) != profile:
        raise ClientError("登录身份已变化，请重新同步。")
    with storage.writing(root) as db:
        for item, graph in entries:
            db.execute(
                """INSERT INTO ads_versions(owner,version,digest,graph) VALUES (?,?,?,?)
                   ON CONFLICT(owner,version) DO UPDATE SET graph=excluded.graph
                   WHERE excluded.digest=ads_versions.digest""",
                (profile.device_id, item["version"], item["digest"], json.dumps(graph)),
            )
            saved = db.execute(
                "SELECT digest FROM ads_versions WHERE owner=? AND version=?",
                (profile.device_id, item["version"]),
            ).fetchone()
            if saved[0] != item["digest"]:
                raise ClientError("同一版本的工作流摘要发生变化，已停止同步。")
        default = entries[0][0]["version"] if entries else None
        result = db.execute(
            """INSERT INTO ads_catalog VALUES(?,?,?,?)
               ON CONFLICT(owner) DO UPDATE SET revision=excluded.revision,
               version=excluded.version, role=excluded.role
               WHERE excluded.revision >= ads_catalog.revision""",
            (profile.device_id, data["revision"], default, data["role"]),
        )
    if result.rowcount:
        _capability_synced.add(key)
    return data


def definition(root: Path, profile: Profile, version: str, digest: str = "") -> tuple[str, str, dict]:
    """A new task uses the current default. Resume only accepts the exact pinned revision."""
    if not profile.member or not profile.token_ref:
        raise ClientError("请先登录总控，使用管理员已发布的工作流。")
    with closing(storage._read(root)) as db:
        if not digest:
            default = db.execute(
                "SELECT version FROM ads_catalog WHERE owner=?", (profile.device_id,)
            ).fetchone()
            if not default or not default["version"]:
                raise ClientError("尚未同步到已发布的开户流程。")
            if version and version != default["version"]:
                raise ClientError("默认版本已变化，请刷新工作流后重试。")
            version = default["version"]
        row = db.execute(
            "SELECT * FROM ads_versions WHERE owner=? AND version=?", (profile.device_id, version)
        ).fetchone()
    if not row and not digest:
        raise ClientError("缺少已发布的工作流，请重新同步。")
    item = {"workflow_id": WORKFLOW_ID, "version": version, "digest": digest or row["digest"]}
    try:
        graph = _validate(item, json.loads(row["graph"])) if row else _fetch(profile, item)
    except (TypeError, ValueError):
        raise ClientError("本机工作流已损坏，请同步后重试。") from None
    return version, item["digest"], graph
