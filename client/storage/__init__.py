"""Per-install SQLite state. Secrets live exclusively in the OS credential vault."""

import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout


class ClientError(Exception):
    """A message suitable for display. Never include raw HTTP or vault errors."""


@dataclass(frozen=True)
class Profile:
    device_id: str
    alias: str = ""
    server_url: str = ""
    member: str = ""
    token_ref: str = ""
    installation_key: str = field(default="", repr=False)
    installation_id: str = ""


@dataclass(frozen=True)
class HubSettings:
    address: str = "http://127.0.0.1:6873"
    group_code: str = ""
    allowed: tuple[str, ...] = ()
    key_ref: str = ""
    status_field: str = "containerCodes"
    opened: str = "0"
    closed: str = "3"


@dataclass(frozen=True)
class Hold:
    group_code: str
    container_code: str
    marker: str
    state: str = "OPENING"
    pid: int | None = None
    created: float | None = None


def client_dir() -> Path:
    if override := os.getenv("AM_CLIENT_DIR"):
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "AutoMagic"
    return Path.home() / ".auto-magic"


def _read(data_dir: Path) -> sqlite3.Connection:
    url = (data_dir / "client.db").resolve().as_uri()
    db = sqlite3.connect(f"{url}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def writing(data_dir: Path):
    with closing(sqlite3.connect(data_dir / "client.db")) as db, db:
        yield db


@contextmanager
def operation(data_dir: Path):
    """Serialize all local mutations with the independent updater."""
    try:
        with FileLock(data_dir / "operation.lock", timeout=0):
            if (data_dir / "updates" / "switch.json").exists():
                raise ClientError("正在切换版本，请稍后再试。")
            yield
    except Timeout as exc:
        raise ClientError("本机正在处理另一项操作，请稍后再试。") from exc


def initialize(data_dir: Path) -> None:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with writing(data_dir) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS local_profile (
                id INTEGER PRIMARY KEY CHECK(id=1), device_id TEXT NOT NULL,
                alias TEXT NOT NULL DEFAULT '', server_url TEXT NOT NULL DEFAULT '',
                member TEXT NOT NULL DEFAULT '', token_ref TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS installation_identity (
                id INTEGER PRIMARY KEY CHECK(id=1),
                installation_key TEXT NOT NULL,
                installation_id TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS account_devices (
                server_url TEXT NOT NULL, member TEXT NOT NULL, device_id TEXT NOT NULL UNIQUE,
                PRIMARY KEY(server_url, member)
            );
            CREATE TABLE IF NOT EXISTS hub_settings (
                id INTEGER PRIMARY KEY CHECK(id=1), address TEXT NOT NULL,
                group_code TEXT NOT NULL, key_ref TEXT NOT NULL,
                status_field TEXT NOT NULL, opened TEXT NOT NULL, closed TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS environments (
                group_code TEXT, container_code TEXT,
                PRIMARY KEY(group_code, container_code)
            );
            CREATE TABLE IF NOT EXISTS workflow_runs (
                run_id TEXT PRIMARY KEY, container_code TEXT NOT NULL,
                workflow_id TEXT NOT NULL, version TEXT NOT NULL,
                package_digest TEXT NOT NULL, started INTEGER NOT NULL, duration_ms INTEGER,
                outcome TEXT NOT NULL, needs_check INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS task_settings (
                id INTEGER PRIMARY KEY CHECK(id=1), max_concurrency INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                run_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, row_number INTEGER NOT NULL,
                container_code TEXT NOT NULL, owner TEXT, latest INTEGER NOT NULL DEFAULT 0,
                finished INTEGER NOT NULL DEFAULT 0, UNIQUE(batch_id, row_number)
            );
            CREATE TABLE IF NOT EXISTS task_events (
                run_id TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL,
                pending_device TEXT, PRIMARY KEY(run_id, sequence)
            );
            CREATE INDEX IF NOT EXISTS pending_task_events
                ON task_events(pending_device) WHERE pending_device IS NOT NULL;
            CREATE TABLE IF NOT EXISTS task_conflicts (run_id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS ads_step_log (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, started TEXT NOT NULL,
                operation TEXT NOT NULL, detail TEXT NOT NULL, outcome TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '', duration_ms INTEGER
            );
            CREATE INDEX IF NOT EXISTS ads_step_log_run ON ads_step_log(run_id, id);
            CREATE TABLE IF NOT EXISTS ads_catalog (
                owner TEXT PRIMARY KEY, revision INTEGER NOT NULL, version TEXT, role TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ads_versions (
                owner TEXT, version TEXT, digest TEXT NOT NULL, graph TEXT NOT NULL,
                PRIMARY KEY(owner,version)
            );
            CREATE TABLE IF NOT EXISTS ads_runs (
                owner TEXT, task_id TEXT, environment TEXT NOT NULL, mode TEXT NOT NULL,
                version TEXT NOT NULL, digest TEXT NOT NULL, stage TEXT, status TEXT NOT NULL,
                message TEXT NOT NULL, updated TEXT NOT NULL, key_ref TEXT, sealed BLOB,
                snapshot TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(owner,task_id)
            );
            CREATE TABLE IF NOT EXISTS ads_api_intents (
                fingerprint TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS ads_api_projects (
                owner TEXT NOT NULL, task_id TEXT NOT NULL, ref TEXT NOT NULL,
                PRIMARY KEY(owner, task_id)
            );
            CREATE TABLE IF NOT EXISTS ads_cleanup (
                owner TEXT NOT NULL, key_ref TEXT NOT NULL, PRIMARY KEY(owner,key_ref)
            );
            CREATE TABLE IF NOT EXISTS environment_holds (
                group_code TEXT, container_code TEXT, marker TEXT NOT NULL,
                state TEXT NOT NULL, pid INTEGER, created REAL,
                PRIMARY KEY(group_code, container_code)
            );
        """)
        db.execute("INSERT OR IGNORE INTO local_profile(id,device_id) VALUES(1,?)", (str(uuid4()),))
        # A random local correlation key, independent of usernames and editable aliases.
        # It is never a substitute for account authentication or a bearer token.
        db.execute(
            "INSERT OR IGNORE INTO installation_identity(id,installation_key) VALUES(1,?)",
            (str(uuid4()),),
        )
        # Older builds retained the member after logout. Migrate the device before
        # clearing that field. A signed-in profile keeps its credential unchanged.
        db.execute("""
            INSERT OR IGNORE INTO account_devices(server_url,member,device_id)
            SELECT server_url,member,device_id FROM local_profile
            WHERE server_url<>'' AND member<>''
        """)
        db.execute("UPDATE local_profile SET member='' WHERE token_ref='' AND member<>''")


def profile(data_dir: Path) -> Profile:
    with closing(_read(data_dir)) as db:
        row = db.execute(
            "SELECT device_id,alias,server_url,member,token_ref FROM local_profile WHERE id=1"
        ).fetchone()
        if not row:
            raise ClientError("本机设备资料缺失。")
        # The launcher runs a read-only self-test before upgrading a legacy database.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='installation_identity'"
        ).fetchone():
            return Profile(**row)
        identity = db.execute(
            "SELECT installation_key,installation_id FROM installation_identity WHERE id=1"
        ).fetchone()
        if not identity:
            raise ClientError("本机安装标识缺失。")
        return Profile(**row, **identity)


def login_identity(data_dir: Path, address: str, username: str, current: Profile) -> str:
    """Select an account's stable ID without committing an attempted login."""
    with closing(_read(data_dir)) as db:
        row = db.execute(
            "SELECT device_id FROM account_devices WHERE server_url=? AND member=?",
            (address, username),
        ).fetchone()
        if row:
            return row["device_id"]
        claimed = db.execute(
            "SELECT 1 FROM account_devices WHERE device_id=?", (current.device_id,)
        ).fetchone()
    # Only the first member can claim the initial UUID of an unused install.
    return str(uuid4()) if claimed else current.device_id


def save_profile(data_dir: Path, value: Profile, *, previous: Profile | None = None) -> None:
    """Commit the identity mapping and the active session in one transaction."""
    with writing(data_dir) as db:
        expected = previous.device_id if previous else value.device_id
        if value.member:
            db.execute(
                "INSERT INTO account_devices(server_url,member,device_id) VALUES(?,?,?) "
                "ON CONFLICT(server_url,member) DO NOTHING",
                (value.server_url, value.member, value.device_id),
            )
            if not db.execute(
                "SELECT 1 FROM account_devices WHERE server_url=? AND member=? AND device_id=?",
                (value.server_url, value.member, value.device_id),
            ).fetchone():
                raise ClientError("设备身份与本机记录不一致。")
        if value.installation_id:
            db.execute(
                "UPDATE installation_identity SET installation_id=? WHERE id=1",
                (value.installation_id,),
            )
        updated = db.execute(
            "UPDATE local_profile SET device_id=:device_id, alias=:alias, server_url=:server_url, "
            "member=:member, token_ref=:token_ref WHERE id=1 AND device_id=:expected",
            {**asdict(value), "expected": expected},
        )
        if updated.rowcount != 1:
            raise ClientError("设备资料已变更，请重新打开客户端。")


def settings(data_dir: Path) -> HubSettings:
    with closing(_read(data_dir)) as db:
        row = db.execute(
            "SELECT address,group_code,key_ref,status_field,opened,closed FROM hub_settings WHERE id=1"
        ).fetchone()
        if not row:
            return HubSettings()
        ids = db.execute(
            "SELECT container_code FROM environments WHERE group_code=? ORDER BY rowid",
            (row["group_code"],),
        )
        return HubSettings(**row, allowed=tuple(r[0] for r in ids))


def save_settings(data_dir: Path, value: HubSettings) -> None:
    with writing(data_dir) as db:
        db.execute(
            "INSERT OR REPLACE INTO hub_settings VALUES "
            "(1,:address,:group_code,:key_ref,:status_field,:opened,:closed)",
            asdict(value),
        )
        db.execute("DELETE FROM environments")
        db.executemany(
            "INSERT INTO environments VALUES(?,?)", [(value.group_code, code) for code in value.allowed]
        )


def holds(data_dir: Path) -> dict[str, Hold]:
    with closing(_read(data_dir)) as db:
        return {
            r["container_code"]: Hold(**r)
            for r in db.execute(
                "SELECT group_code,container_code,marker,state,pid,created FROM environment_holds"
            )
        }


def set_hold(data_dir: Path, value: Hold) -> None:
    with writing(data_dir) as db:
        db.execute(
            "INSERT OR REPLACE INTO environment_holds VALUES "
            "(:group_code,:container_code,:marker,:state,:pid,:created)",
            asdict(value),
        )


def release(data_dir: Path, value: Hold) -> None:
    with writing(data_dir) as db:
        db.execute(
            "DELETE FROM environment_holds WHERE group_code=? AND container_code=? AND marker=?",
            (value.group_code, value.container_code, value.marker),
        )


def is_idle(data_dir: Path) -> bool:
    # Called by the updater under operation.lock. Fail closed even on an unreadable DB.
    try:
        with closing(_read(data_dir)) as db:
            return db.execute("SELECT 1 FROM environment_holds LIMIT 1").fetchone() is None
    except sqlite3.Error:
        return False


def self_test(data_dir: Path) -> None:
    with closing(_read(data_dir)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ClientError("本地数据库自检失败。")
        db.execute("SELECT group_code,container_code FROM environments LIMIT 1")
    profile(data_dir)
    settings(data_dir)
    holds(data_dir)
