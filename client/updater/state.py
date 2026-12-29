"""Durable update journal, independent of the database being upgraded."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


def atomic_json(path: Path, payload: dict):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
        temp = Path(f.name)
        try:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def journal(data_dir: Path):
    folder = data_dir / "updates"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "state.db", timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS policy(
                id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, digest TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attempts(
                release_id TEXT PRIMARY KEY, update_id TEXT, seq INTEGER, stage TEXT
            );
            CREATE TABLE IF NOT EXISTS attempt_owners(
                release_id TEXT PRIMARY KEY, device_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY, body TEXT, blocked INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS retry_required(digest TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS quarantine(digest TEXT PRIMARY KEY);
        """)
        yield db


def revision(data_dir: Path) -> int:
    with journal(data_dir) as db:
        row = db.execute("SELECT revision FROM policy").fetchone()
        return row[0] if row else 0


def accept(data_dir: Path, policy: dict) -> bool:
    """Advance the replay floor before download, never on failed verification."""
    with journal(data_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT revision,digest FROM policy").fetchone()
        number, digest = policy["revision"], policy["sha256"]
        if last and (number < last[0] or (number == last[0] and digest != last[1])):
            raise ValueError("过期或冲突的策略")
        db.execute("INSERT OR REPLACE INTO policy VALUES (1,?,?)", (number, digest))
        return not db.execute("SELECT 1 FROM quarantine WHERE digest=?", (digest,)).fetchone()


def record(data_dir: Path, task: dict, stage: str, error: str | None = None):
    """An interrupted switch may finish twice. Persist its result exactly once."""
    with journal(data_dir) as db:
        db.execute("BEGIN IMMEDIATE")
        release = task["release_id"]
        attempt = db.execute("SELECT * FROM attempts WHERE release_id=?", (release,)).fetchone()
        # Installed updaters still write the original four-column attempts
        # table. Keep its sequence monotonic, but never share an attempt ID
        # or suppress another account's progress for the same release.
        owner = db.execute(
            "SELECT device_id FROM attempt_owners WHERE release_id=?", (release,)
        ).fetchone()
        same_device = attempt and owner and owner["device_id"] == task["device_id"]
        if same_device and attempt["stage"] == stage and stage != "DOWNLOADING":
            return
        db.execute("INSERT OR REPLACE INTO attempt_owners VALUES (?,?)", (release, task["device_id"]))
        uid = attempt["update_id"] if same_device else None
        if not uid or attempt["stage"] in {"FAILED", "ROLLED_BACK", "SUCCEEDED"}:
            uid = str(uuid4())
        seq = 1 if not attempt else attempt["seq"] + 1
        body = dict(
            device_id=task["device_id"],
            release_id=release,
            policy_revision=task["revision"],
            update_id=uid,
            sequence=seq,
            from_version=task["old"],
            target_version=task["version"],
            actual_version=task["version"] if stage == "SUCCEEDED" else task["old"],
            stage=stage,
            occurred_at=datetime.now(UTC).isoformat(),
            error_code=error,
        )
        db.execute(
            "INSERT OR REPLACE INTO attempts VALUES (?,?,?,?)",
            (release, uid, seq, stage),
        )
        db.execute("INSERT INTO events(body) VALUES (?)", (json.dumps(body),))
        if error == "UPDATE_PREPARE":
            db.execute("INSERT OR IGNORE INTO retry_required VALUES (?)", (task["sha256"],))
        if stage == "ROLLED_BACK":
            db.execute("INSERT OR IGNORE INTO quarantine VALUES (?)", (task["sha256"],))


def needs_retry(data_dir: Path, digest: str, manual: bool) -> bool:
    """Never restart the desktop app in a loop after an installer preparation error."""
    with journal(data_dir) as db:
        if manual:
            db.execute("DELETE FROM retry_required WHERE digest=?", (digest,))
        return bool(db.execute("SELECT 1 FROM retry_required WHERE digest=?", (digest,)).fetchone())
