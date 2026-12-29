"""Execute a published Google Ads workflow in one HubStudio environment."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, CancelledError, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from filelock import FileLock, Timeout

from contracts.ads_catalog import graph_digest, normalize_graph
from contracts.tasks import MAX_CONCURRENCY, BlockedReason, ErrorCode, Step, TaskEvent, TaskStatus

from . import ads_api, ads_browser, ads_catalog, storage
from .ads_flow import Flow, Pause
from .ads_inputs import AdsRequest, parse_request
from .ads_state import RESUMABLE, Checkpoint, find, public_result
from .ads_state import history as history
from .hubstudio import Environments
from .storage import ClientError, Profile
from .tasks import journal
from .tasks.resources import REASONS, Monitor
from .workflows.transport import Unconfirmed

DRAFT_VERSION = "0.0.0"
logger = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def controller(root: Path) -> Environments:
    return Environments(root)


@contextmanager
def _exclusive(root: Path, profile: Profile, task_id: str) -> Iterator[None]:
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


@dataclass
class _Attempt:
    """One reporting run for an existing task. Never reuse a finished event stream."""

    record: Checkpoint
    last: TaskEvent

    def report(self, step: Step) -> None:
        event = journal.advance(self.last, step, "running")
        journal.save(self.record.root, event)
        self.last = event

    def finish(self, status: TaskStatus, message: str, code: ErrorCode = "EXECUTION") -> dict[str, Any]:
        if self.record.state.get("pending"):
            status, code = "unknown", "UNCONFIRMED"
            if self.record.state["pending"].startswith("nav:"):
                message += " 导航结果待核对，禁止重复点击。"
            else:
                message = ("原环境或原标签页无法确认，请核对上一次提交，禁止重提。"
                           if self.last.step in {"queue", "prepare"} else
                           "上一步提交尚无明确回执，请在原浏览器核对。")
        if self.record.state.get("api_job", {}).get("waiting"):
            status, code = "unknown", "UNCONFIRMED"
            message += " API 操作结果待核实，请保留原标签页，禁止重提。"
        if status == "reviewing":
            self.record.state["query_later"] = True
        details: dict[str, Any] = {}
        if status in ("failed", "paused", "unknown"):
            details.update(
                needs_check=True, failed_step=self.last.step,
                error_code="UNCONFIRMED" if status == "unknown" else code,
            )
        event = journal.advance(self.last, "finish", status, **details)
        with self.record.saving(message, status) as (db, result):
            journal.save(self.record.root, event, connection=db)
        self.last = event
        return result


def _register(
    root: Path, profile: Profile, records: list[Checkpoint], *, new_batch: bool = False,
) -> list[_Attempt]:
    """Admit every validated row before opening any browser, or roll back the whole batch."""
    batch_id = uuid4().hex
    attempts: list[_Attempt] = []
    with storage.operation(root), ExitStack() as stack:
        if storage.profile(root) != profile:
            raise ClientError("登录账号已切换，请重新选择任务。")
        if new_batch:
            for record in records:
                stack.enter_context(record.provision())
        with storage.writing(root) as db:
            for index, record in enumerate(records, 1):
                legacy = record.state.pop("batch", {})
                row = record.snapshot.setdefault("source_row", legacy.get("row_number", index))
                event = journal.register_ads(db, profile, record.task.environment, record.version, batch_id, row)
                # Correlation stays local. The event stream contains neither task ID nor credentials.
                record.snapshot.setdefault("first_run_id", event.run_id)
                record.snapshot["last_run_id"] = event.run_id
                record.snapshot["attempt"] = record.snapshot.get("attempt", 0) + 1
                if new_batch:
                    record.insert(db)
                attempts.append(_Attempt(record, event))
    return attempts


def _run(
    attempt: _Attempt, profile: Profile, bridge: ads_browser.Bridge,
    progress: Callable[[str], None], stop: Callable[[], bool],
) -> dict[str, Any]:
    record = attempt.record

    def report(stage: Step, message: str) -> None:
        attempt.report(stage)
        progress(message)

    def stopped() -> bool:
        return stop() or storage.profile(record.root) != profile

    try:
        if record.task.mode == "api":
            status, message = ads_api.ApiFlow(record, bridge, report, stopped).run()
        else:
            ads_api.remember_plan(record)
            status, message = Flow(record, bridge, report, stopped).run()
            if status == "verified" and record.state.get("api_plan"):
                ads_api.activate_plan(record)
                status, message = ads_api.ApiFlow(record, bridge, report, stopped).run()
            elif status == "completed" and record.state.get("api_plan"):
                raise Pause("尚未核实验证通过，已保留原任务，未启动 API 作业。")
    except Unconfirmed as exc:
        status, message = "unknown", str(exc)
    except (Pause, ClientError) as exc:
        status, message = "paused", str(exc)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("ads_flow_interrupted", extra={
            "run_id": attempt.last.run_id, "stage": attempt.last.step, "error_type": type(exc).__name__,
        })
        status, message = "unknown", "本次操作结果待核对，请检查原环境。"
    return attempt.finish(status, message)


def _launch(
    attempt: _Attempt, profile: Profile, progress: Callable[[str], None],
    stop: Callable[[], bool], hub: Environments,
) -> dict[str, Any]:
    record = attempt.record
    if stop() or storage.profile(record.root) != profile:
        return attempt.finish("paused", "任务已暂停，请从原记录继续。", "INTERRUPTED")

    marker = record.state.get("marker")
    pending = bool(
        record.state.get("pending") or record.state.get("awaiting_person")
        or record.state.get("manual_terms") or record.state.get("manual_payment")
        or (record.task.mode == "api" and (record.state.get("tab") or record.state.get("api_continuation")
                                        or record.state.get("api_job", {}).get("waiting")))
    )
    if pending and (not marker or not record.state.get("tab")):
        return attempt.finish("unknown", "原浏览器信息缺失。")

    def bind(instance: str) -> None:
        if instance != record.state.get("marker"):
            if pending:
                raise Unconfirmed("上一步正在等待原环境的回执。")
            record.state.pop("tab", None)
            record.state["marker"] = instance
            record.save("已记录本次浏览器环境。")

    progress("正在核对当前任务的环境归属和扩展版本…")
    record.stage = "prepare"
    with record.saving("正在核对环境和扩展版本…", "running") as (db, _):
        event = journal.advance(attempt.last, "prepare", "running")
        journal.save(record.root, event, connection=db)
    attempt.last = event
    try:
        with ads_browser.session(
            hub, record.task.environment, resume_marker=marker, on_bind=bind, require_existing=pending,
            progress=progress,
        ) as (bridge, hold):
            bind(hold.marker)
            result = _run(attempt, profile, bridge, progress, stop)
    except Unconfirmed as exc:
        if attempt.last.step == "finish":
            raise
        return attempt.finish("unknown", str(exc), "CONNECT")
    except ClientError as exc:
        if attempt.last.step == "finish":
            raise
        return attempt.finish("paused", str(exc), "CONNECT")
    # Keep the exact page available to the operator when waiting or when the
    # result is ambiguous. Only the owner of the launch can close the browser.
    if result["status"] not in RESUMABLE and not record.draft:
        try:
            hub.close(record.task.environment, expected=hold)
            if record.task.environment in storage.holds(record.root):
                raise ClientError("尚未确认关闭。")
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
        attempt, = _register(root, profile, [record])
        return _launch(attempt, profile, progress, stop, hub or controller(root))


def _supplement(record, new_task):
    """Replace task material explicitly, never retarget or erase the submission ledger."""
    old = record.task
    update = parse_request(asdict(new_task))
    if record.state.get("pending") or record.state.get("awaiting_person") or old.mode in {"check", "api"}:
        raise ClientError("仅查询或提交待核对的任务不能更新资料。")
    if (
        update.task_id != old.task_id
        or update.environment != old.environment
        or update.mode not in {old.mode, "resume"}
        or update.version not in ("", record.version)
    ):
        raise ClientError("补充资料的任务编号、环境、模式或版本与原任务不符。")
    cid = record.state.get("cid") or old.params["cid"]
    if (cid and update.params["cid"] != cid) or (
        old.params["email"] and update.params["email"] != old.params["email"]
    ):
        raise ClientError("请在补充资料中核对原邮箱及已绑定的 CID。")
    if old.params.get("website_url") and update.params.get("website_url") != old.params["website_url"]:
        raise ClientError("补充资料的网站地址与原任务不符。")
    if old.params.get("api_project") != update.params.get("api_project"):
        raise ClientError("补充资料不能改变原任务的 Cloud 项目。")
    record.task = replace(update, mode=old.mode)
    record.save("已更新本次任务资料，保留已使用的授权记录。", "paused")


def resume(
    root: Path,
    task_id: str,
    progress=lambda _: None,
    stop=lambda: False,
    *,
    hub=None,
    supplement: Path | None = None,
):
    profile = _profile(root)
    with _exclusive(root, profile, task_id):
        record = _load(root, profile, task_id)
        if supplement:
            from .ads_inputs import load_tasks

            row = find(root, profile.device_id, task_id)
            if row["status"] not in {"paused", "supplement"}:
                raise ClientError("只有已暂停或需要补充资料的任务可以变更参数。")
            tasks = load_tasks(supplement)
            if len(tasks) != 1:
                raise ClientError("请只提供所选任务的一条完整记录。")
            _supplement(record, tasks[0])
        held = storage.holds(root)
        if record.task.environment not in held and len(held) >= journal.get_limit(root):
            raise ClientError("并发名额已满，请核对 HubStudio 保留的环境并刷新，再从原任务继续。")
        attempt, = _register(root, profile, [record])
        return _launch(attempt, profile, progress, stop, hub or controller(root))


def run_batch(
    root: Path, requests: list[AdsRequest], progress: Callable[[str], None],
    stop: Callable[[], bool], *, hub: Environments | None = None, limit: int = 1,
    usage: Callable[[int, int, BlockedReason | None], None] = lambda running, queued, reason: None,
    monitor: Monitor | None = None,
) -> list[dict[str, Any]]:
    """Admit the whole batch first. A retained browser still consumes one slot."""
    if type(limit) is not int or not 1 <= limit <= MAX_CONCURRENCY:
        raise ClientError("并发上限超出范围。")
    if not requests:
        return []
    profile = _profile(root)
    pinned = ads_catalog.cached(root)["items"]
    if not pinned:
        raise ClientError("请先同步已发布的开户流程。")
    default = pinned[0]
    tasks: list[AdsRequest] = []
    ids: set[str] = set()
    for raw in requests:
        task = parse_request(asdict(raw))
        if task.version and task.version != default["version"]:
            raise ClientError("所选工作流已更新，请重新核对任务。")
        if task.task_id in ids or find(root, profile.device_id, task.task_id):
            raise ClientError("发现重复任务编号，请从原任务继续或为新业务更换编号。")
        ids.add(task.task_id)
        tasks.append(task)

    version, _, graph = ads_catalog.definition(root, profile, default["version"], default["digest"])
    browser = hub or controller(root)
    records = [Checkpoint(root, profile.device_id, task, version, graph, False, stage="queue")
               for task in tasks]
    attempts = _register(root, profile, records, new_batch=True)

    def run(index: int) -> dict[str, Any]:
        task = tasks[index]

        def notify(message: str) -> None:
            progress(f"{task.task_id} · {message}")

        with _exclusive(root, profile, task.task_id):
            row = find(root, profile.device_id, task.task_id)
            if not row or row["status"] != "queued" or row["key_ref"] != records[index].key_ref:
                raise ClientError("排队记录已发生变化，请核对原任务。")
            return _launch(attempts[index], profile, notify, stop, browser)

    queue = list(range(len(tasks)))
    active: dict[Future[dict[str, Any]], int] = {}
    results: dict[int, dict[str, Any]] = {}
    blocked: BlockedReason | None = None
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="ads") as pool:
        while active or queue:
            busy = {tasks[i].environment for i in active.values()} | set(storage.holds(root))
            capacity, blocked = monitor.read().capacity(limit) if monitor else (limit, None)
            for index in queue.copy():
                if not capacity or len(busy) >= limit or stop() or storage.profile(root) != profile:
                    break
                if tasks[index].environment in busy:
                    continue
                busy.add(tasks[index].environment)
                queue.remove(index)
                active[pool.submit(run, index)] = index
                capacity -= 1
            usage(len(active), len(queue), blocked if queue else None)
            if not active:
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                index = active.pop(future)
                attempt = attempts[index]
                try:
                    results[index] = future.result()
                except CancelledError:
                    raise
                except Exception as exc:
                    # Isolate the failed worker from other rows. Do not log browser data or inputs.
                    logger.warning("ads_batch_row_interrupted", extra={
                        "run_id": attempt.last.run_id, "stage": attempt.last.step,
                        "error_type": type(exc).__name__,
                    })
                    # The checkpoint could already be terminal if only cleanup failed.
                    if attempt.last.step == "finish":
                        results[index] = public_result(root, profile.device_id, tasks[index].task_id)
                    else:
                        untouched = attempt.last.step == "queue"
                        try:
                            results[index] = attempt.finish(
                                "paused" if untouched else "unknown",
                                "未能启动，请从原任务继续。" if untouched else "环境异常，请核对原任务。",
                                "INTERNAL",
                            )
                        except ClientError:
                            # A recovery flow already owns this row; never
                            # overwrite its newer pending/marker/tab state.
                            results[index] = public_result(root, profile.device_id, tasks[index].task_id)
                progress(f"{tasks[index].task_id} · {results[index]['message']}")
    interrupted = stop() or storage.profile(root) != profile
    for index in queue:
        reason = ("批次已暂停，尚未启动。" if interrupted else
                  REASONS[blocked] + "，尚未启动。" if blocked else
                  "环境被占用或并发名额已满，尚未启动。请核对 HubStudio 并刷新。")
        try:
            results[index] = attempts[index].finish(
                "paused", reason + "请从原记录继续。", "INTERRUPTED" if interrupted else "RESOURCE_TIMEOUT",
            )
        except ClientError:
            # Another consumer resumed this row after admission. Keep its new
            # pending/marker/tab checkpoint and return the current durable row.
            logger.warning("ads_batch_row_superseded", extra={
                "run_id": attempts[index].last.run_id,
                "task_id": tasks[index].task_id,
            })
            results[index] = public_result(root, profile.device_id, tasks[index].task_id)
    return [results[index] for index in range(len(tasks))]


def _editor_source(root: Path, profile: Profile) -> dict[str, Any] | None:
    """Only the verified catalog determines executable fields. Never send task inputs."""
    catalog = ads_catalog.sync(root)
    if storage.profile(root) != profile or catalog["role"] != "admin":
        raise ClientError("只有当前登录的管理员可打开开户编辑器。")
    current = ads_catalog.cached(root)
    published = [
        {key: item[key] for key in ("workflow_id", "version", "digest")} for item in catalog["items"]
    ]
    if current["revision"] != catalog["revision"] or current["role"] != "admin" or current["items"] != published:
        raise ClientError("工作流目录已变化，请重新同步后再打开。")
    if not current["items"]:
        return None
    item = current["items"][0]
    version, digest, graph = ads_catalog.definition(root, profile, item["version"])
    if digest != item["digest"]:
        raise ClientError("工作流摘要已变化，请重新同步后再打开。")
    return {
        "version": version,
        "digest": digest,
        "nodeIds": {step["label"]: step["id"] for step in graph["nodes"]},
        "intervalSeconds": graph["nodes"][-1]["data"]["intervalSeconds"],
    }


def open_editor(
    root: Path, environment: str, *, ready: Callable[[str], None] = lambda _: None,
    stop: Callable[[], bool] = lambda: False,
) -> None:
    """Run the authenticated draft bridge while its Automa dashboard is open."""
    import base64

    from .ads_inputs import editor_row, parse_json_tasks

    profile = _profile(root)
    source = _editor_source(root, profile)
    hub = controller(root)
    with ads_browser.session(hub, environment) as (bridge, hold):
        if storage.profile(root) != profile or stop():
            raise ClientError("调试已取消或登录账号已切换。")
        response = bridge.send("admin", environment=environment, source=source)
        if response.get("error") == "editor-open":
            raise ClientError("请保存并关闭已打开的 Automa 编辑器，再加载当前版本。")
        if not response.get("editor") or response.get("digest") != (source and source["digest"]):
            raise ClientError("未能核对 Automa 加载的工作流，请检查扩展版本。")
        editor = response["editor"]
        label = f"中控版本 {source['version']}" if source else "内置模板（尚未发布）"
        ready(f"Automa 已打开{label}。关闭编辑器窗口后结束调试会话。")
        while not stop() and storage.profile(root) == profile:
            received = bridge.send("take", editor=editor)
            if received.get("closed"):
                return
            job = received.get("job")
            if not job:
                time.sleep(0.35)
                continue
            connection_id = received["connectionId"]
            last_checked = 0.0
            connected = True

            def notify(message):
                nonlocal connected
                connected = bridge.send(
                    "notify", connectionId=connection_id, value={"message": message}
                )["connected"]

            def stopped():
                nonlocal last_checked, connected
                if not connected or stop():
                    return True
                if time.monotonic() - last_checked >= 1:
                    connected = bridge.send("notify", connectionId=connection_id)["connected"]
                    last_checked = time.monotonic()
                return not connected

            try:
                if job["source"] == "excel":
                    task = editor_row(
                        base64.b64decode(job["excel"], validate=True),
                        job["row"],
                        job.get("attachments", {}),
                    )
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
                    attempt, = _register(root, profile, [record])
                    result = _run(attempt, profile, bridge, notify, stopped)
                reply = {"done": True, "message": result["message"]}
            except ClientError as exc:
                reply = {"error": str(exc)}
            except (ValueError, KeyError, TypeError):
                reply = {"error": "请检查手动触发器、节点连线和任务格式。"}
            bridge.send("notify", connectionId=connection_id, value=reply)


def output(result: dict):
    """CLI output is deliberately restricted to the public checkpoint projection."""
    print(json.dumps(result, ensure_ascii=False), flush=True)
