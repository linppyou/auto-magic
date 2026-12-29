"""Background update checks. The UI calls check() and flush() on separate workers."""

import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from uuid import UUID
from zipfile import BadZipFile, ZipFile

import httpx
from filelock import FileLock, Timeout

from client import storage
from client.reporting import origin
from client.version import APP_VERSION, UPDATER_VERSION
from contracts.archive import validate
from contracts.release import verify_bundle, version_tuple

from .state import accept, atomic_json, journal, needs_retry, record, revision
from .switch import spawn

__all__ = ["check", "flush", "revision"]


def _install_root() -> Path | None:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parents[2]
    return None


def _http(url: str, token: str):
    return httpx.Client(
        base_url=origin(url) + "/api/v1/",
        timeout=httpx.Timeout(20, connect=5),
        trust_env=False,
        headers={"Authorization": f"Bearer {token}"},
    )


def flush(data_dir: Path, report_url: str, device_id: str, token: str) -> None:
    """Retry pending events in order. An invalid row must not block later reports."""
    try:
        with journal(data_dir) as db:
            # Select the signed-in account before limiting the batch. Otherwise
            # 50 offline reports from a different member would block this device.
            pending = db.execute(
                "SELECT id,body FROM events WHERE blocked=0 "
                "AND json_extract(body, '$.device_id')=? ORDER BY id LIMIT 50",
                (device_id,),
            ).fetchall()
        if not pending:
            return
        with _http(report_url, token) as api:
            for row in pending:
                body = json.loads(row["body"])
                if body["device_id"] != device_id:
                    continue
                response = api.post("ingest/update-events", json=body)
                with journal(data_dir) as db:
                    if response.status_code in (400, 409, 422):
                        db.execute(
                            "UPDATE events SET blocked=1 WHERE id=? AND body=?",
                            (row["id"], row["body"]),
                        )
                    else:
                        response.raise_for_status()
                        db.execute(
                            "DELETE FROM events WHERE id=? AND body=?",
                            (row["id"], row["body"]),
                        )
    except (httpx.HTTPError, storage.ClientError):
        return


def _target(api, root: Path):
    response = api.get("updates/check").raise_for_status().json()
    if response["release_id"] is None and response["metadata"] is None:
        return None
    policy = verify_bundle(json.dumps(response["metadata"]).encode(), None, root)
    return {
        **policy,
        "release_id": str(UUID(response["release_id"])),
        "metadata": response["metadata"],
        "changelog": response.get("changelog") or "",
    }


def _download(api, folder: Path, root: Path, task: dict, progress):
    ready = folder / "staged.zip"
    part = folder / "download.part"
    metadata = json.dumps(task["metadata"]).encode()
    if ready.exists():
        try:
            verify_bundle(metadata, ready, root)
            return
        except ValueError:
            ready.unlink()
    record(folder.parent, task, "DOWNLOADING")
    size = task["size"]
    if shutil.disk_usage(folder).free < size + 64 * 1024**2:
        raise OSError("磁盘空间不足")
    try:
        with api.stream("GET", "updates/packages/" + task["artifact_id"]) as stream:
            stream.raise_for_status()
            previous = -1
            with part.open("wb") as f:
                for chunk in stream.iter_bytes(256 * 1024):
                    if f.tell() + len(chunk) > size:
                        raise ValueError("包长度不符")
                    f.write(chunk)
                    percent = f.tell() * 100 // size
                    if percent != previous:
                        progress(f"正在下载 {task['version']} · {percent}%")
                        previous = percent
                f.flush()
                os.fsync(f.fileno())
        verify_bundle(metadata, part, root)
        os.replace(part, ready)
    finally:
        part.unlink(missing_ok=True)


def _run(data_dir: Path, api, device_id: str, progress, manual: bool):
    install = _install_root()
    root = (install or data_dir) / "root.json"
    folder = data_dir / "updates"
    marker = folder / "switch.json"
    if marker.exists():
        progress("版本切换尚未完成，请通过启动器重新启动。")
        return "ERROR"
    target = _target(api, root)
    if not target:
        progress("暂无适用的新版本")
        return "OK"
    allowed = accept(data_dir, target)
    if version_tuple(target["version"]) <= version_tuple(APP_VERSION):
        progress(f"当前已是最新版本 {APP_VERSION}\n{target['changelog']}")
        return "OK"
    if not allowed:
        progress(f"{target['version']} 曾自检失败，已隔离，等待修复版本。")
        return "OK"
    if version_tuple(target["min_updater"]) > version_tuple(UPDATER_VERSION):
        progress("更新器不兼容，请联系管理员修复安装。")
        return "ERROR"
    if needs_retry(data_dir, target["sha256"], manual):
        progress("上次安装准备未完成，请检查可用空间和目录权限后手动检查更新。")
        return "OK"
    task = dict(target, device_id=device_id, old=APP_VERSION)
    progress(f"发现 {task['version']} · {task['changelog']}")
    if not install:
        progress(f"发现 {task['version']}，源码运行模式只检查版本。{task['changelog']}")
        return "OK"

    def waiting(message: str):
        record(data_dir, task, "WAITING_IDLE")
        progress(message)
        return "WAIT"

    try:
        _download(api, folder, root, task, progress)
        # Check extraction space before asking the application to exit.
        with ZipFile(folder / "staged.zip") as archive:
            required = validate(archive) + (data_dir / "client.db").stat().st_size + 64 * 1024**2
        if shutil.disk_usage(install).free < required:
            raise OSError("磁盘空间不足")
        try:
            with FileLock(data_dir / "workflow.lock", timeout=0):
                if not storage.is_idle(data_dir):
                    # The fixed Windows launcher and updater import this package
                    # but do not ship the HubStudio controller.
                    from client.hubstudio import Environments

                    progress(f"{task['version']} 已就绪，正在复核本机环境占用…")
                    Environments(data_dir).reconcile_holds_for_update()
                # Keep the lock until switch.json blocks all future environment changes.
                with FileLock(data_dir / "operation.lock", timeout=0):
                    if not storage.is_idle(data_dir):
                        return waiting(
                            f"{task['version']} 已就绪，请关闭本机持有的环境，"
                            f"或在 HubStudio 核实待检查环境后刷新。\n{task['changelog']}"
                        )
                    try:
                        fresh = _target(api, root)
                    except httpx.HTTPError:
                        return waiting("暂时无法复查发布状态，保留当前版本。")
                    if not fresh or any(
                        fresh[k] != target[k] for k in ("release_id", "revision", "sha256", "version")
                    ):
                        return waiting("目标已变更，稍后重新检查。")
                    atomic_json(folder / "metadata.json", task.pop("metadata"))
                    task.pop("changelog")
                    record(data_dir, task, "INSTALLING")
                    atomic_json(marker, dict(task, phase="READY"))
                    try:
                        spawn([str(install / "Updater.exe"), "--apply"])
                    except OSError:
                        marker.unlink()
                        raise
                    return "EXIT"
        except Timeout:
            return waiting("正在操作环境，空闲后自动升级。")
    except (ValueError, BadZipFile, OSError, httpx.HTTPError) as exc:
        code = "UPDATE_DOWNLOAD" if isinstance(exc, httpx.HTTPError) else "UPDATE_INVALID"
        record(data_dir, task, "FAILED", code)
        raise


def check(
    data_dir: Path,
    report_url: str,
    update_url: str,
    device_id: str,
    token: str,
    progress: Callable[[str], None],
    *,
    manual: bool = False,
) -> str:
    try:
        # The registered origin is the only service allowed to receive this bearer token.
        if origin(report_url) != origin(update_url):
            raise ValueError
        with (
            FileLock(data_dir / "check.lock", timeout=0),
            _http(update_url, token) as api,
        ):
            return _run(data_dir, api, device_id, progress, manual)
    except Timeout:
        progress("已有更新检查正在进行")
        return "WAIT"
    except httpx.HTTPError:
        progress("更新源暂时不可用，请检查网络和设备凭据。")
    except OSError:
        progress("无法暂存更新，请检查磁盘空间和目录权限。")
    except (KeyError, ValueError, TypeError, BadZipFile, storage.ClientError):
        progress("更新校验失败，请检查信任根、发布策略和更新包。")
    return "ERROR"
