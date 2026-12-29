"""Execute a published Google Ads workflow in one HubStudio environment."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from contracts.ads_catalog import graph_digest, normalize_graph

from . import ads_browser, ads_catalog, storage
from .ads_flow import Flow
from .ads_inputs import AdsRequest, parse_request, validate_new_environments
from .ads_state import RESUMABLE, Checkpoint, enqueue, find
from .ads_state import history as history
from .hubstudio import Environments
from .storage import ClientError, Profile
from .tasks import journal
from .tasks.resources import REASONS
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


def _new(
    root: Path,
    profile: Profile,
    request: AdsRequest,
    draft: dict | None = None,
    *,
    expected_team: str = "",
):
    if find(root, profile.device_id, request.task_id):
        raise ClientError("任务编号已存在，请从原记录继续或使用新的业务编号。")
    if draft is None:
        version, _, graph = ads_catalog.definition(root, profile, request.version)
    else:
        if ads_catalog.sync(root)["role"] != "admin":
            raise ClientError("只有管理员可调试工作流。")
        version, graph = DRAFT_VERSION, normalize_graph(draft)
    record = Checkpoint(root, profile.device_id, request, version, graph, draft is not None)
    if expected_team:
        record.state["team"] = expected_team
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
    batch = record.state.pop("batch", {})
    if batch:
        record.save("正在启动本行任务。")
    last = journal.enqueue_ads(record.root, profile, record.task.environment, record.version, **batch)
    # Keep the local task linked to its latest attempt, including after a resume.
    record.snapshot["run_id"] = last.run_id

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
    except ClientError as exc:
        status, message = "paused", str(exc)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        status, message = "unknown", "本次操作结果待核对，请检查原环境。"
    if record.state.get("pending"):
        status = "unknown"
        message = "上一步提交尚无明确回执，暂停并等待核对。"
    elif record.state.get("graph_pending"):
        status = "unknown"
        message = "上一步画布操作尚无明确结果，暂停并等待核对。"
    if status == "reviewing":
        record.state["query_later"] = True
    result = record.save(message, status)
    details = {}
    if status in ("failed", "paused", "unknown"):
        details.update(
            needs_check=True,
            failed_step=record.stage,
            error_code="UNCONFIRMED" if status == "unknown" else "EXECUTION",
        )
    journal.save(record.root, journal.advance(last, "finish", status, **details))
    return result


def _provision(
    record: Checkpoint, profile: Profile, progress: Callable, stop: Callable, hub: Environments
):
    """Resolve a new environment once, before entering the normal execution path."""
    setup = record.state.setdefault("provision", {"marker": uuid4().hex})
    configuration = record.task.new_environment or setup["configuration"]
    messages = {
        "creating": "正在创建 HubStudio 环境…",
        "created": "已创建环境，正在核对代理和分组…",
        "binding": "正在关联 Gmail 账号…",
        "ready": "已核对新环境、代理和 Gmail 账号。",
        "manual": "已核对新环境和代理，如需登录，请在新环境中完成。",
    }

    def check_owner():
        if stop() or storage.profile(record.root) != profile:
            raise ClientError("环境准备已暂停，请从原任务继续。")

    def checkpoint(phase: str, code: str):
        if phase in ("creating", "binding"):
            check_owner()
        if code:
            if record.task.environment and record.task.environment != code:
                raise ClientError("HubStudio 返回了不同的环境，请核对原任务。")
            if not record.task.environment:
                # The environment is also authenticated data for the encrypted
                # payload. Rebind the two in the same SQLite update.
                record.task = replace(record.task, environment=code, new_environment={})
                setup["configuration"] = configuration
            setup["team"] = hub.api.groups.get(code, "")
        setup["phase"] = phase
        if phase in ("ready", "manual"):
            if setup.get("team"):
                record.state["team"] = setup["team"]
            record.state.pop("provision")
        record.save(messages[phase])
        progress(messages[phase])

    with hub.operation():
        check_owner()
        code = hub.api.provision_environment(
            email=record.task.params["email"],
            name=configuration["name"],
            group=configuration["group"],
            password=configuration["email_password"],
            proxy={
                "type": configuration["proxy_type"],
                "host": configuration["proxy_host"],
                "port": configuration["proxy_port"],
                "username": configuration["proxy_username"],
                "password": configuration["proxy_password"],
            },
            marker=setup["marker"],
            team=setup.get("team", ""),
            code=record.task.environment,
            pending=setup.get("phase", ""),
            checkpoint=checkpoint,
        )
        if not code or code != record.task.environment or "provision" in record.state:
            raise ClientError("新环境尚未核对完成，请从原任务继续。")
        check_owner()


def _launch(record, profile, progress, stop, hub):
    if stop():
        return record.save("已暂停，等待继续。", "paused")
    progress("正在核对环境和扩展版本…")
    marker = record.state.get("marker")
    try:
        if record.task.new_environment or "provision" in record.state:
            _provision(record, profile, progress, stop, hub)
        with ads_browser.session(
            hub,
            record.task.environment,
            resume_marker=marker,
            expected_team=record.state.get("team"),
        ) as (bridge, hold):
            if marker != hold.marker:
                record.state.pop("tab", None)
            if hold.group_code:
                record.state["team"] = hold.group_code
            record.state["marker"] = hold.marker
            record.save("已确认本次环境和插件。")
            result = _run(record, profile, bridge, progress, stop)
    except ClientError as exc:
        if record.key:
            provisioning = record.state.get("provision", {}).get("phase")
            uncertain = (
                record.state.get("pending")
                or record.state.get("graph_pending")
                or provisioning in {"creating", "binding"}
            )
            return record.save(str(exc), "unknown" if uncertain else "paused")
        raise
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
        return _launch(record, profile, progress, stop, hub or controller(root))


def _supplement(record, new_task):
    """Replace task material explicitly, never retarget or erase the submission ledger."""
    old = record.task
    update = parse_request(asdict(new_task))
    if old.new_environment or "provision" in record.state or update.new_environment:
        raise ClientError("请先从原任务完成环境核对。补充资料时使用已创建的环境 ID。")
    if record.state.get("pending") or record.state.get("graph_pending") or old.mode == "check":
        raise ClientError("仅查询或操作待核对的任务不能更新资料。")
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
        return _launch(record, profile, progress, stop, hub or controller(root))


def run_batch(
    root: Path,
    requests: list[AdsRequest],
    progress,
    stop,
    *,
    hub=None,
    expected_team: str | None = None,
    limit=1,
    usage=lambda running, queued, reason: None,
    monitor=None,
):
    """Run independent environments concurrently, one row per environment at a time."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    hub = hub or controller(root)
    pinned = ads_catalog.cached(root)["items"]
    if not pinned:
        raise ClientError("请先同步已发布的开户流程。")
    profile = _profile(root)
    default = pinned[0]
    tasks = []
    ids = set()
    for task in requests:
        task = parse_request(asdict(task))
        if task.version and task.version != default["version"]:
            raise ClientError("所选工作流已更新，请重新核对任务。")
        if task.task_id in ids or find(root, profile.device_id, task.task_id):
            raise ClientError("发现重复任务编号，请从原任务继续或为新业务更换编号。")
        ids.add(task.task_id)
        tasks.append(task)

    validate_new_environments(tasks)
    version, _, graph = ads_catalog.definition(root, profile, default["version"], default["digest"])
    batch_id = uuid4().hex
    queue = [
        Checkpoint(
            root,
            profile.device_id,
            task,
            version,
            graph,
            False,
            state={"batch": {"batch_id": batch_id, "row_number": index}},
        )
        for index, task in enumerate(tasks, 1)
    ]
    if not queue or stop():
        return []
    # The selection belongs to this task, even if it waits or is resumed after a restart.
    if expected_team:
        for record in queue:
            if record.task.environment:
                record.state["team"] = expected_team
    progress("正在加密暂存本批次资料…")
    enqueue(queue)

    def run(record):
        task = record.task

        def notify(message):
            progress(f"{task.task_id} · {message}")

        with _exclusive(root, profile, task.task_id):
            row = find(root, profile.device_id, task.task_id)
            if row["status"] != "queued" or row["key_ref"] != record.key_ref:
                raise ClientError("排队记录已发生变化，请核对原任务。")
            result = _launch(record, profile, notify, stop, hub)
            notify(result["message"])
            return result

    active = {}
    held = set()
    results = []
    with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="ads") as pool:
        while active or (queue and not stop()):
            busy = {record.task.environment for record in active.values()} | held
            capacity, blocked = monitor.read().capacity(limit) if monitor else (limit, None)
            if not stop():
                for record in queue.copy():
                    if len(active) + len(held) >= limit or not capacity:
                        break
                    environment = record.task.environment
                    if environment and environment in busy:
                        continue
                    busy.add(environment)
                    queue.remove(record)
                    active[pool.submit(run, record)] = record
                    capacity -= 1
            usage(len(active), len(queue), blocked if queue else None)
            if not active:
                if blocked and queue:
                    progress(REASONS[blocked] + "，剩余任务已加密暂存。")
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                record = active.pop(future)
                try:
                    result = future.result()
                except ClientError as exc:
                    result = {"status": "failed", "message": str(exc)}
                    progress(str(exc))
                results.append(result)
                if record.task.environment in storage.holds(root):
                    held.add(record.task.environment)
    for record in queue:
        results.append(record.save("任务仍在排队，可在环境空闲后继续。", "queued"))
    return results


def open_editor(
    root: Path, environment: str, *, expected_team: str = "", ready=lambda _: None, stop=lambda: False
):
    """Run the authenticated draft bridge while its Automa dashboard is open."""
    import base64

    from .ads_inputs import editor_row, parse_json_tasks

    def check_cancelled():
        if stop():
            raise ClientError("已取消打开 Automa 编辑器。")

    check_cancelled()
    profile = _profile(root)
    ready("正在核对管理员权限…")
    if ads_catalog.sync(root)["role"] != "admin":
        raise ClientError("只有管理员可打开开户编辑器。")
    check_cancelled()
    hub = controller(root)
    ready("正在核对所选 HubStudio 环境和 Automa 扩展…")
    with ads_browser.session(
        hub, environment, expected_team=expected_team, check_cancelled=check_cancelled, progress=ready
    ) as (bridge, hold):
        check_cancelled()
        ready("正在打开 Automa 编辑器…")
        check_cancelled()
        editor = bridge.send("admin", environment=environment)["editor"]
        ready("已打开 Automa 编辑器。关闭编辑器窗口后结束调试会话。")
        while not stop() and storage.profile(root) == profile:
            received = bridge.send("take", editor=editor)
            if received.get("closed") or stop():
                return
            job = received.get("job")
            if not job:
                time.sleep(1)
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
                if task.new_environment:
                    raise ClientError("新建环境任务请从客户端发起，编辑器在当前环境调试。")
                if task.environment != environment:
                    raise ClientError("参数中的环境与当前调试环境不一致。")
                with _exclusive(root, profile, task.task_id):
                    record = _new(root, profile, task, job["graph"], expected_team=hold.group_code)
                    record.state["marker"] = hold.marker
                    result = _run(record, profile, bridge, notify, stopped)
                reply = {"done": True, "message": result["message"]}
            except ClientError as exc:
                reply = {"error": str(exc)}
            except (ValueError, KeyError, TypeError):
                reply = {"error": "请检查手动触发器、节点连线和任务格式。"}
            bridge.send("notify", connectionId=connection_id, value=reply)


def output(result: dict):
    """CLI output is deliberately restricted to the public checkpoint projection."""
    print(json.dumps(result, ensure_ascii=False), flush=True)
