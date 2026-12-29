"""Encrypted, owner-scoped work in progress and non-sensitive Ads task history."""

import base64
import json
import os
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from contracts.ads_catalog import graph_digest, normalize_graph

from . import storage
from .ads_inputs import AdsRequest, parse_request
from .storage import ClientError, vault

PUBLIC = "task_id,environment,mode,version,stage,status,message,updated,snapshot"
RESUMABLE = {"running", "paused", "unknown", "reviewing", "supplement"}


def _origin(owner: str) -> str:
    return "auto-magic/ads-task/" + owner


def _public(row) -> dict:
    data = dict(row)
    snapshot = json.loads(data.pop("snapshot"))
    return {**data, **snapshot}


def history(root: Path) -> list[dict]:
    owner = storage.profile(root).device_id
    with closing(storage._read(root)) as db:
        rows = db.execute(
            f"SELECT {PUBLIC} FROM ads_runs WHERE owner=? ORDER BY updated DESC LIMIT 1000", (owner,)
        )
        return [_public(row) for row in rows]


def find(root: Path, owner: str, task_id: str):
    with closing(storage._read(root)) as db:
        return db.execute(
            "SELECT * FROM ads_runs WHERE owner=? AND task_id=?", (owner, task_id)
        ).fetchone()


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Checkpoint:
    root: Path
    owner: str
    task: AdsRequest
    version: str
    graph: dict
    draft: bool
    state: dict = field(default_factory=dict, repr=False)
    snapshot: dict = field(default_factory=dict)
    key_ref: str = field(default="", repr=False)
    key: bytes = field(default=b"", repr=False)
    stage: str = "ads_target"

    def _aad(self) -> bytes:
        return json.dumps([
            "ads-1", self.owner, self.task.task_id, self.task.environment,
            self.version, graph_digest(self.graph),
        ]).encode()

    def _seal(self) -> bytes:
        # Never put raw task data in the UI history, timeline or reporting outbox.
        payload = dict(task=asdict(self.task), state=self.state, graph=self.graph, draft=self.draft)
        nonce = os.urandom(12)
        return nonce + AESGCM(self.key).encrypt(nonce, json.dumps(payload).encode(), self._aad())

    def begin(self):
        self.key = AESGCM.generate_key(bit_length=256)
        origin = _origin(self.owner)
        self.key_ref = vault.write(origin, base64.b64encode(self.key).decode("ascii"))
        try:
            with storage.writing(self.root) as db:
                db.execute(
                    """INSERT INTO ads_runs
                       (owner,task_id,environment,mode,version,digest,stage,status,message,updated,key_ref,sealed)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (self.owner, self.task.task_id, self.task.environment, self.task.mode, self.version,
                     graph_digest(self.graph), self.stage, "running", "已保存任务", _stamp(),
                     self.key_ref, self._seal()),
                )
        except Exception:
            vault.forget(origin, self.key_ref)
            raise

    @classmethod
    def restore(cls, root: Path, row):
        if not row or row["status"] not in RESUMABLE or not row["sealed"] or not row["key_ref"]:
            raise ClientError("这条任务已结束或缺少恢复资料。")
        key = vault.read(_origin(row["owner"]), row["key_ref"])
        try:
            key = base64.b64decode(key, validate=True)
            data = row["sealed"]
            aad = json.dumps([
                "ads-1", row["owner"], row["task_id"], row["environment"], row["version"], row["digest"],
            ]).encode()
            payload = json.loads(AESGCM(key).decrypt(data[:12], data[12:], aad))
            task = parse_request(payload["task"])
            graph = normalize_graph(payload["graph"])
            if (task.task_id != row["task_id"] or task.environment != row["environment"]
                    or graph_digest(graph) != row["digest"]):
                raise ValueError
            return cls(
                root, row["owner"], task, row["version"], graph, payload["draft"], payload["state"],
                json.loads(row["snapshot"]), row["key_ref"], key, row["stage"],
            )
        except (ValueError, TypeError, KeyError, InvalidTag):
            raise ClientError("本机任务解密或完整性校验失败，请核对原账号和版本。") from None

    def save(self, message: str, status: str = "running") -> dict:
        retain = status in RESUMABLE
        stamp = _stamp()
        sealed = self._seal() if retain else None
        with storage.writing(self.root) as db:
            result = db.execute(
                """UPDATE ads_runs SET stage=?,status=?,message=?,updated=?,snapshot=?,sealed=?,key_ref=?
                   WHERE owner=? AND task_id=? AND key_ref=?""",
                (self.stage, status, message, stamp, json.dumps(self.snapshot), sealed,
                 self.key_ref if retain else None, self.owner, self.task.task_id, self.key_ref),
            )
            if result.rowcount != 1:
                raise ClientError("任务记录已变化，已停止执行。")
        if not retain:
            vault.forget(_origin(self.owner), self.key_ref)
            self.key = b""
        return {
            "task_id": self.task.task_id, "environment": self.task.environment,
            "mode": self.task.mode, "version": self.version, "stage": self.stage,
            "message": message, "status": status, "updated": stamp, **self.snapshot,
        }
