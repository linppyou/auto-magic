"""Encrypted, owner-scoped work in progress and non-sensitive Ads task history."""

import base64
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from contracts.ads_catalog import graph_digest, normalize_graph

from . import storage
from .ads_inputs import AdsRequest, parse_request
from .storage import ClientError, vault

PUBLIC = "task_id,environment,mode,version,stage,status,message,updated,snapshot"
RESUMABLE = {"queued", "running", "paused", "unknown", "reviewing", "supplement", "api_pending"}
_cleanup_lock = Lock()


def _origin(owner: str) -> str:
    return "auto-magic/ads-task/" + owner


def _public(row) -> dict:
    data = dict(row)
    snapshot = json.loads(data.pop("snapshot"))
    return {**data, **snapshot}


def history(root: Path) -> list[dict]:
    profile = storage.profile(root)
    if not profile.token_ref:
        return []
    owner = profile.device_id
    retry_cleanup(root, owner)
    with closing(storage._read(root)) as db:
        # A full import must not push an older recoverable task out of the UI.
        rows = db.execute(
            f"""SELECT {PUBLIC} FROM ads_runs WHERE owner=? AND (
                   sealed IS NOT NULL OR rowid IN (
                       SELECT rowid FROM ads_runs WHERE owner=? AND sealed IS NULL
                       ORDER BY updated DESC, rowid DESC LIMIT 1000
                   )
               ) ORDER BY updated DESC, rowid DESC""", (owner, owner),
        )
        return [_public(row) for row in rows]


def find(root: Path, owner: str, task_id: str):
    with closing(storage._read(root)) as db:
        return db.execute(
            "SELECT * FROM ads_runs WHERE owner=? AND task_id=?", (owner, task_id)
        ).fetchone()


def public_result(root: Path, owner: str, task_id: str) -> dict[str, Any]:
    with closing(storage._read(root)) as db:
        row = db.execute(
            f"SELECT {PUBLIC} FROM ads_runs WHERE owner=? AND task_id=?", (owner, task_id),
        ).fetchone()
        if not row:
            raise ClientError("本地任务记录缺失，请先核对。")
        return _public(row)


def _stamp() -> str:
    return datetime.now(UTC).isoformat()


def retry_cleanup(root: Path, owner: str) -> None:
    """Keep concurrent workers from deleting the same pending vault reference."""
    with _cleanup_lock:
        with closing(storage._read(root)) as db:
            pending = db.execute("SELECT key_ref FROM ads_cleanup WHERE owner=?", (owner,)).fetchall()
        for row in pending:
            if vault.forget(_origin(owner), row["key_ref"]):
                with storage.writing(root) as db:
                    db.execute(
                        "DELETE FROM ads_cleanup WHERE owner=? AND key_ref=?", (owner, row["key_ref"])
                    )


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
        return json.dumps(
            [
                "ads-1",
                self.owner,
                self.task.task_id,
                self.task.environment,
                self.version,
                graph_digest(self.graph),
            ]
        ).encode()

    def _seal(self) -> bytes:
        # Never put raw task data in the UI history, timeline or reporting outbox.
        payload = dict(task=asdict(self.task), state=self.state, graph=self.graph, draft=self.draft)
        nonce = os.urandom(12)
        return nonce + AESGCM(self.key).encrypt(nonce, json.dumps(payload).encode(), self._aad())

    @contextmanager
    def provision(self) -> Iterator[None]:
        """Keep the key only if the whole registration transaction committed."""
        if self.key_ref:
            raise ClientError("此任务已入队，请从原任务继续。")
        self.key = AESGCM.generate_key(bit_length=256)
        origin = _origin(self.owner)
        self.key_ref = vault.write(origin, base64.b64encode(self.key).decode("ascii"))
        committed = False
        try:
            yield
            committed = True
        finally:
            if not committed:
                key_ref = self.key_ref
                self.key = b""
                self.key_ref = ""
                if not vault.forget(origin, key_ref):
                    with storage.writing(self.root) as db:
                        db.execute("INSERT OR IGNORE INTO ads_cleanup VALUES(?,?)", (self.owner, key_ref))

    def insert(self, db: sqlite3.Connection) -> None:
        """Insert the encrypted checkpoint next to its initial queue event."""
        if not self.key_ref or not self.key:
            raise ClientError("任务未完成加密准备。")
        try:
            db.execute(
                """INSERT INTO ads_runs
                   (owner,task_id,environment,mode,version,digest,stage,status,message,updated,key_ref,sealed,snapshot)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.owner,
                    self.task.task_id,
                    self.task.environment,
                    self.task.mode,
                    self.version,
                    graph_digest(self.graph),
                    self.stage,
                    "queued",
                    "已加密暂存，等待运行。",
                    _stamp(),
                    self.key_ref,
                    self._seal(),
                    json.dumps(self.snapshot),
                ),
            )
        except sqlite3.IntegrityError:
            raise ClientError("存在已登记的任务编号，请从原任务继续。") from None

    def begin(self) -> None:
        enqueue([self])

    @classmethod
    def restore(cls, root: Path, row):
        if not row or row["status"] not in RESUMABLE or not row["sealed"] or not row["key_ref"]:
            raise ClientError("这条任务已结束或缺少恢复资料。")
        key = vault.read(_origin(row["owner"]), row["key_ref"])
        try:
            key = base64.b64decode(key, validate=True)
            data = row["sealed"]
            aad = json.dumps(
                [
                    "ads-1",
                    row["owner"],
                    row["task_id"],
                    row["environment"],
                    row["version"],
                    row["digest"],
                ]
            ).encode()
            payload = json.loads(AESGCM(key).decrypt(data[:12], data[12:], aad))
            task = parse_request(payload["task"])
            graph = normalize_graph(payload["graph"])
            if (
                task.task_id != row["task_id"]
                or task.environment != row["environment"]
                or graph_digest(graph) != row["digest"]
            ):
                raise ValueError
            return cls(
                root,
                row["owner"],
                task,
                row["version"],
                graph,
                payload["draft"],
                payload["state"],
                json.loads(row["snapshot"]),
                row["key_ref"],
                key,
                row["stage"],
            )
        except (ValueError, TypeError, KeyError, InvalidTag):
            raise ClientError("本机任务解密或完整性校验失败，请核对原账号和版本。") from None

    @contextmanager
    def saving(self, message: str, status: str) -> Iterator[tuple[sqlite3.Connection, dict[str, Any]]]:
        """Commit local state and an optional outbox event before retiring the key."""
        retain = status in RESUMABLE
        stamp = _stamp()
        sealed = self._seal() if retain else None
        with storage.writing(self.root) as db:
            result = db.execute(
                """UPDATE ads_runs SET stage=?,status=?,message=?,updated=?,snapshot=?,sealed=?,key_ref=?,mode=?
                   WHERE owner=? AND task_id=? AND key_ref=?""",
                (
                    self.stage,
                    status,
                    message,
                    stamp,
                    json.dumps(self.snapshot),
                    sealed,
                    self.key_ref if retain else None,
                    self.task.mode,
                    self.owner,
                    self.task.task_id,
                    self.key_ref,
                ),
            )
            if result.rowcount != 1:
                raise ClientError("任务记录已变化，已停止执行。")
            if not retain:
                db.execute("INSERT OR IGNORE INTO ads_cleanup VALUES(?,?)", (self.owner, self.key_ref))
            yield db, {
                "task_id": self.task.task_id,
                "environment": self.task.environment,
                "mode": self.task.mode,
                "version": self.version,
                "stage": self.stage,
                "message": message,
                "status": status,
                "updated": stamp,
                **self.snapshot,
            }
        if not retain:
            self.key = b""
            retry_cleanup(self.root, self.owner)

    def save(self, message: str, status: str = "running") -> dict[str, Any]:
        with self.saving(message, status) as (_, result):
            return result

    def reserve_api_intent(self, action: str, message: str) -> None:
        """Commit the same-project write guard and encrypted checkpoint together."""
        job = self.state["api_job"]
        digest = sha256(f"api-v1/{job['project']}/{action}".encode()).hexdigest()
        with self.saving(message, "running") as (db, _):
            created = db.execute("INSERT OR IGNORE INTO ads_api_intents VALUES (?)", (digest,))
            if not created.rowcount:
                raise ClientError("本机已有该项目的同类操作记录，请核对原任务，禁止重复提交。")


def enqueue(records: list[Checkpoint]) -> None:
    """Encrypt a batch before committing any queue rows or opening a browser."""
    if not records:
        return
    root, owner = records[0].root, records[0].owner
    with ExitStack() as stack:
        for record in records:
            if record.root != root or record.owner != owner:
                raise ClientError("任务所属的本机账号不一致。")
            stack.enter_context(record.provision())
        with storage.writing(root) as db:
            for record in records:
                record.insert(db)
