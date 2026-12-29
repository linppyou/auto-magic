"""Fixed launcher and independent updater. Run only after the desktop app exits."""

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, suppress
from pathlib import Path
from zipfile import ZipFile

from filelock import FileLock, Timeout

from client.storage import client_dir, is_idle
from contracts.archive import validate
from contracts.release import verify_bundle, version_tuple

from .state import accept, atomic_json, read_json, record


def executable(root: Path, version: str) -> Path:
    version_tuple(version)
    return root / "versions" / version / "AutoMagicApp.exe"


def extract(package: Path, dest: Path):
    """Reject traversal, alternate data streams, aliases, links and oversized ZIPs."""
    with ZipFile(package) as z:
        size = validate(z)
        if size + 64 * 1024**2 > shutil.disk_usage(dest.parent).free:
            raise ValueError("磁盘空间不足")
        dest.mkdir()
        for item in z.infolist():
            if item.is_dir():
                continue
            output = dest / item.filename
            output.parent.mkdir(parents=True, exist_ok=True)
            with z.open(item) as source, output.open("xb") as target:
                shutil.copyfileobj(source, target)


def copy_database(source: Path, dest: Path):
    """SQLite backup also captures committed WAL changes."""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(dest)) as out:
            src.backup(out)
            if out.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("备份校验失败")


def spawn(args: list[str], **options) -> subprocess.Popen:
    # A one-file PyInstaller child must not inherit the parent's temporary bundle.
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.update(options)
    return subprocess.Popen(args, env=env, cwd=Path(args[0]).parent)


def self_test(program: Path, version: str):
    child = spawn(
        [str(program), "--self-test"], AM_EXPECTED_VERSION=version, QT_QPA_PLATFORM="offscreen"
    )
    try:
        if child.wait(timeout=60) != 0:
            raise RuntimeError("新版本自检未通过")
    except subprocess.TimeoutExpired:
        child.kill()  # Only our isolated self-test, never a browser or the desktop app.
        child.wait()
        raise


def _finish(root: Path, data: Path, task: dict):
    folder = data / "updates"
    state = task["phase"]
    if state == "COMMITTED":
        record(data, task, "SUCCEEDED")
    elif state == "BACKED_UP":
        # No client has been allowed to write since this backup.
        copy_database(folder / "backup.db", data / "client.db")
        atomic_json(root / "current.json", {"version": task["old"]})
        record(data, task, "ROLLED_BACK", "UPDATE_ROLLED_BACK")
    else:
        record(data, task, "FAILED", "UPDATE_PREPARE")
    (folder / "switch.json").unlink()
    for path in (folder / "backup.db", folder / "staged.zip"):
        with suppress(OSError):
            path.unlink(missing_ok=True)


def apply_or_recover(root: Path, data: Path, *, apply: bool):
    """Caller holds both locks. On interrupted installation prefer the old version."""
    folder = data / "updates"
    marker = folder / "switch.json"
    if not marker.exists():
        return
    task = read_json(marker)
    if not apply or task["phase"] != "READY":
        _finish(root, data, task)
        return
    temp = root / "versions" / ".incoming"
    try:
        package = folder / "staged.zip"
        policy = verify_bundle((folder / "metadata.json").read_bytes(), package, root / "root.json")
        if (
            not all(task[k] == v for k, v in policy.items())
            or not accept(data, policy)
            or version_tuple(task["version"]) <= version_tuple(task["old"])
            or read_json(root / "current.json")["version"] != task["old"]
            or not is_idle(data)
        ):
            raise ValueError("切换条件已变化")
        program = executable(root, task["version"])
        if temp.exists():
            shutil.rmtree(temp)
        extract(package, temp)
        if program.parent.exists():
            # An interrupted pre-commit install may leave an unused directory.
            shutil.rmtree(program.parent)
        temp.rename(program.parent)
        copy_database(data / "client.db", folder / "backup.db")
        atomic_json(marker, {**task, "phase": "BACKED_UP"})
        atomic_json(root / "current.json", {"version": task["version"]})
        self_test(program, task["version"])
        atomic_json(marker, {**task, "phase": "COMMITTED"})
    except Exception:
        # Recover both pre-commit failures and partial switches using the durable phase.
        _finish(root, data, read_json(marker))
    else:
        _finish(root, data, {**task, "phase": "COMMITTED"})


def main():
    root, data = Path(sys.executable).resolve().parent, client_dir()
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    apply = "--apply" in sys.argv
    try:
        with FileLock(data / "launch.lock", timeout=0):
            with (
                FileLock(data / "app.lock", timeout=60 if apply else 0),
                FileLock(data / "operation.lock", timeout=15),
            ):
                apply_or_recover(root, data, apply=apply)
                program = executable(root, read_json(root / "current.json")["version"])
            spawn([str(program)])
    except Timeout:
        return 1
    return 0
