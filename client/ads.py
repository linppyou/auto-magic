"""Execute a published Google Ads workflow in one HubStudio environment."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from filelock import FileLock, Timeout

from contracts.ads_catalog import graph_digest, normalize_graph

from . import ads_browser, ads_catalog, storage
from .ads_flow import Flow, Pause
from .ads_inputs import AdsRequest, parse_request
from .ads_state import RESUMABLE, Checkpoint, find
from .ads_state import history as history
from .hubstudio import Environments
from .storage import ClientError, Profile
from .tasks import journal
from .workflows.transport import Unconfirmed

DRAFT_VERSION = "0.0.0"


@lru_cache(maxsize=8)
def controller(root: Path) -> Environments:
    return Environments(root)


@contextmanager
def _exclusive(root: Path, profile: Profile, task_id: str):
    identity = sha256((profile.device_id + "/" + task_id).encode()).hexdigest()
    try:
        with FileLock(root / ("ads-" + identity + ".lock"), timeout=0):
            if storage.profile(root) != profile:
                raise ClientError("登录账号已切换，请重新选择任务。")
            yield
    except Timeout:
        raise ClientError("此任务正在运行，请等待当前操作完成。") from None


def _profile(root: Path):
    profile = storage.profile(root)
    if not profile.token_ref or not profile.member:
        raise ClientError("请先登录总控后使用开户工作流。")
    return profile


def _new(root: Path, profile: Profile, request: AdsRequest, draft: dict | None = None):
    if find(root, profile.device_id, request.task_id):
        raise ClientError("任务编号已存在，请从原记录继续或使用新的业务编号。")
    if draft is None:
        version, _, graph = ads_catalog.definition(root, profile, request.version)
    else:
        if ads_catalog.sync(root)["role"] != "admin":
            raise ClientError("只有管理员可调试工作流。")
        version, graph = DRAFT_VERSION, normalize_graph(draft)
    record = Checkpoint(root, profile.device_id, request, version, graph, draft is not None)
    record.begin()
    return record


def _load(root: Path, profile: Profile, task_id: str):
    record = Checkpoint.restore(root, find(root, profile.device_id, task_id))
    if record.draft:
        if ads_catalog.sync(root)["role"] != "admin":
            raise ClientError("只有管理员可继续调试任务。")
    else:
        ads_catalog.definition(root, profile, record.version, graph_digest(record.graph))
    if record.state.get("query_later"):
        record.state.pop("review_until", None)
        record.state.pop("query_later")
    return record


def _run(record: Checkpoint, profile: Profile, bridge, progress: Callable, stop: Callable):
    last = journal.enqueue_ads(record.root, profile, record.task.environment, record.version)

    def report(stage: str, message: str):
        nonlocal last
        event = journal.advance(last, stage, "running")
        journal.save(record.root, event)
        last = event
        progress(message)

    def stopped():
        return stop() or storage.profile(record.root) != profile

    try:
        status, message = Flow(record, bridge, report, stopped).run()
    except Unconfirmed as exc:
        status, message = "unknown", str(exc)
    except (Pause, ClientError) as exc:
        status, message = "paused", str(exc)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        status, message = "unknown", "本次操作结果待核对，请检查原环境。"
    if record.state.get("pending"):
        status = "unknown"
        message = "上一步提交尚无明确回执，暂停并等待核对。"
    if status == "reviewing":
        record.state["query_later"] = True
    result = record.save(message, status)
    details = {}
    if status in ("failed", "paused", "unknown"):
        details.update(
            needs_check=True, failed_step=record.stage,
            error_code="UNCONFIRMED" if status == "unknown" else "EXECUTION",
        )
    journal.save(record.root, journal.advance(last, "finish", status, **details))
    return result


def _launch(record, profile, progress, stop, hub):
    if stop():
        return record.save("已暂停，等待继续。", "paused")
    progress("正在核对环境和扩展版本…")
    marker = record.state.get("marker")
    try:
        with ads_browser.session(hub, record.task.environment, resume_marker=marker) as (bridge, hold):
            if marker != hold.marker:
                record.state.pop("tab", None)
            record.state["marker"] = hold.marker
            record.save("已确认本次环境和插件。")
            result = _run(record, profile, bridge, progress, stop)
    except ClientError as exc:
        if record.key:
            return record.save(str(exc), "unknown" if record.state.get("pending") else "paused")
        raise
    # Keep the exact page available to the operator when waiting or when the
    # result is ambiguous. Only the owner of the launch can close the browser.
    if result["status"] not in RESUMABLE and not record.draft:
        try:
            hub.close(record.task.environment, expected=hold)
        except ClientError:
            result["message"] += " 环境关闭未确认，请核对。"
            with storage.writing(record.root) as db:
                db.execute(
                    "UPDATE ads_runs SET message=? WHERE owner=? AND task_id=?",
                    (result["message"], profile.device_id, record.task.task_id),
                )
    return result


def execute(root: Path, request: AdsRequest, progress=lambda _: None, stop=lambda: False, *, hub=None):
    request = parse_request(asdict(request))
    profile = _profile(root)
    with _exclusive(root, profile, request.task_id):
        record = _new(root, profile, request)
        return _launch(record, profile, progress, stop, hub or controller(root))


def resume(root: Path, task_id: str, progress=lambda _: None, stop=lambda: False, *, hub=None):
    profile = _profile(root)
    with _exclusive(root, profile, task_id):
        record = _load(root, profile, task_id)
        return _launch(record, profile, progress, stop, hub or controller(root))


def run_batch(root: Path, requests: list[AdsRequest], progress, stop, *, hub=None, limit=1):
    """Run independent environments concurrently, one row per environment at a time."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    hub = hub or controller(root)
    pinned = ads_catalog.cached(root)["items"]
    if not pinned:
        raise ClientError("请先同步已发布的开户流程。")
    profile = _profile(root)
    default = pinned[0]
    queue = []
    ids = set()
    for task in requests:
        task = parse_request(asdict(task))
        if task.version and task.version != default["version"]:
            raise ClientError("所选工作流已更新，请重新核对任务。")
        if task.task_id in ids or find(root, profile.device_id, task.task_id):
            raise ClientError("发现重复任务编号，请从原任务继续或为新业务更换编号。")
        ids.add(task.task_id)
        queue.append(task)

    version, _, graph = ads_catalog.definition(root, profile, default["version"], default["digest"])

    def run(task):
        def notify(message):
            progress(f"{task.task_id} · {message}")

        with _exclusive(root, profile, task.task_id):
            if find(root, profile.device_id, task.task_id):
                raise ClientError("任务已存在，请核对原记录。")
            record = Checkpoint(root, profile.device_id, task, version, graph, False)
            record.begin()
            result = _launch(record, profile, notify, stop, hub)
            notify(result["message"])
            return result

    active = {}
    held = set()
    results = []
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="ads") as pool:
        while active or (queue and not stop()):
            busy = set(active.values()) | held
            if not stop():
                for task in queue.copy():
                    if len(active) + len(held) >= limit:
                        break
                    if task.environment in busy:
                        continue
                    busy.add(task.environment)
                    queue.remove(task)
                    active[pool.submit(run, task)] = task.environment
            if not active:
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                environment = active.pop(future)
                try:
                    result = future.result()
                except ClientError as exc:
                    result = {"status": "failed", "message": str(exc)}
                    progress(str(exc))
                results.append(result)
                if environment in storage.holds(root):
                    held.add(environment)
    return results


def open_editor(root: Path, environment: str, *, ready=lambda _: None, stop=lambda: False):
    """Run the authenticated draft bridge while its Automa dashboard is open."""
    import base64

    from .ads_inputs import load_sheet_bytes, parse_json_tasks

    profile = _profile(root)
    if ads_catalog.sync(root)["role"] != "admin":
        raise ClientError("只有管理员可打开开户编辑器。")
    hub = controller(root)
    with ads_browser.session(hub, environment) as (bridge, hold):
        editor = bridge.send("admin", environment=environment)["editor"]
        ready("已打开 Automa 编辑器。关闭编辑器窗口后结束调试会话。")
        while not stop() and storage.profile(root) == profile:
            received = bridge.send("take", editor=editor)
            if received.get("closed"):
                return
            job = received.get("job")
            if not job:
                time.sleep(0.35)
                continue

            def notify(message):
                bridge.send("notify", value={"message": message})

            try:
                if job["source"] == "excel":
                    rows = load_sheet_bytes(base64.b64decode(job["excel"], validate=True))
                    if type(job["row"]) is not int or not 1 <= job["row"] <= len(rows):
                        raise ClientError("请选择工作簿中的一条有效任务。")
                    task = rows[job["row"] - 1]
                elif job["source"] == "json":
                    rows = parse_json_tasks(job["json"])
                    if len(rows) != 1:
                        raise ClientError("编辑器一次只调试一个任务。")
                    task = rows[0]
                else:
                    task = parse_request(job["task"])
                if task.environment != environment:
                    raise ClientError("参数中的环境与当前调试环境不一致。")
                with _exclusive(root, profile, task.task_id):
                    record = _new(root, profile, task, job["graph"])
                    record.state["marker"] = hold.marker
                    result = _run(record, profile, bridge, notify, stop)
                reply = {"done": True, "message": result["message"]}
            except ClientError as exc:
                reply = {"error": str(exc)}
            except (ValueError, KeyError, TypeError):
                reply = {"error": "请检查手动触发器、节点连线和任务格式。"}
            bridge.send("notify", value=reply)


def output(result: dict):
    """CLI output is deliberately restricted to the public checkpoint projection."""
    print(json.dumps(result, ensure_ascii=False), flush=True)
