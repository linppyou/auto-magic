"""Single-run Python executor shared by desktop, batch and standalone debugging."""

import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from .. import storage
from ..hubstudio import Environments
from ..storage import ClientError
from . import bundle, transport

FLOWS = {"registration": "登记表预览", "grouped": "分组登记预览"}
GROUPS = ("体验组", "对照组")
FLOW_VERSION = "1.0.0"
OUTCOMES = {
    "previewed": "预览已核对",
    "unknown": "结果待核实",
    "failed": "执行失败",
    "running": "中断待核实",
    "cancelled": "已取消",
}
_PROGRESS = {
    "prepare": "正在校验自部署插件…",
    "authorize": "正在核对环境授权和状态…",
    "open": "正在启动只读环境并确认进程…",
    "connect": "正在连接 Automa…",
    "execute": "正在执行工作流，等待表单回传…",
    "verify": "正在核对插件返回的结果…",
    "close": "正在释放本次环境…",
}


class LaunchStopped(ClientError):
    """Only raised by the pre-launch resource check."""

    def __init__(self, cancelled: bool):
        self.cancelled = cancelled
        super().__init__("已取消启动。" if cancelled else "等待资源超时，未启动环境。")


class _Mismatch(transport.Unconfirmed):
    """An inconsistent response is distinct from a plugin reporting an unknown result."""


@dataclass(frozen=True)
class Request:
    code: str
    workflow_id: str
    business_key: str = field(repr=False)
    display_name: str = field(repr=False)
    group: str = field(default="", repr=False)
    expected_team: str | None = field(default=None, repr=False, kw_only=True)
    run_id: str = field(default_factory=lambda: uuid4().hex, init=False)

    def validate(self):
        if not re.fullmatch(r"[0-9]{1,32}", self.code):
            raise ClientError("请选择一个已关闭的浏览器环境。")
        if self.workflow_id not in FLOWS:
            raise ClientError("请选择可用的工作流。")
        if not re.fullmatch(r"AM-[0-9]{4,8}", self.business_key):
            raise ClientError("测试编号应为 AM- 加 4 至 8 位数字。")
        if not self.display_name.strip() or not re.fullmatch(r"[\w .·-]{1,36}", self.display_name):
            raise ClientError("名称限 1 至 36 个字，支持中文、字母、数字、空格和 . _ · -")
        if self.workflow_id == "grouped":
            if self.group not in GROUPS:
                raise ClientError("请选择演示分组。")
        elif self.group:
            raise ClientError("普通登记不接受分组参数。")

    def payload(self):
        self.validate()
        inputs = {"business_key": self.business_key, "display_name": self.display_name}
        if self.group:
            inputs["group"] = self.group
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "version": FLOW_VERSION,
            "inputs": inputs,
        }


@dataclass
class Result:
    run_id: str
    code: str
    workflow_id: str
    outcome: str = "failed"
    fields: dict[str, str] = field(default_factory=dict, repr=False)
    detail: str = ""
    cleanup: str = ""
    elapsed: float = 0
    failed_step: str = ""
    error_code: str = ""


def verify(request: Request, response: dict) -> dict[str, str]:
    if not isinstance(response, dict) or any(
        response.get(key) != expected
        for key, expected in (
            ("run_id", request.run_id),
            ("workflow_id", request.workflow_id),
            ("version", FLOW_VERSION),
        )
    ):
        raise _Mismatch("返回的运行编号或工作流版本不匹配，已忽略。")
    if response.get("status") in ("failed", "rejected"):
        raise ClientError("插件拒绝了本次请求或工作流执行失败。")
    if response.get("status") == "unknown":
        raise transport.Unconfirmed("插件未能确认工作流执行结果，请核实。")
    expected_name = (
        f"【{request.group}】{request.display_name}" if request.group else request.display_name
    )
    expected = {"business_key": request.business_key, "display_name": expected_name}
    if response.get("status") != "previewed" or response.get("fields") != expected:
        raise _Mismatch("未收到与本次参数一致的表单结果，请核实。")
    return response["fields"]


def history(root: Path):
    with closing(storage._read(root)) as db:
        return db.execute(
            """SELECT started,container_code,workflow_id,version,run_id,outcome,needs_check
               FROM workflow_runs ORDER BY rowid DESC LIMIT 20"""
        ).fetchall()


def _record_result(root: Path, result: Result):
    with storage.writing(root) as db:
        db.execute(
            """UPDATE workflow_runs SET outcome=?, needs_check=?, duration_ms=?
               WHERE run_id=? AND outcome='running'""",
            (result.outcome, int(bool(result.cleanup)), round(result.elapsed * 1000), result.run_id),
        )


def execute(
    hub: Environments,
    request: Request,
    progress: Callable[[str], None] = lambda _: None,
    *,
    on_step: Callable[[str], None] = lambda _: None,
    before_open: Callable[[], bool] = lambda: True,
) -> Result:
    """Run once. For concurrency share the same Environments instance.

    on_step receives only stable step names. before_open can defer launch by
    returning False, or abort before launch by raising ClientError.
    """
    request.validate()
    root = hub.data_dir
    started = time.monotonic()
    result = Result(request.run_id, request.code, request.workflow_id)
    with hub.workflow(request.code):
        with hub.operation(), storage.writing(root) as db:
            inserted = db.execute(
                """INSERT INTO workflow_runs
                (run_id,container_code,workflow_id,version,package_digest,started,outcome)
                VALUES(?,?,?,?,?,?,'running') ON CONFLICT(run_id) DO NOTHING""",
                (
                    request.run_id,
                    request.code,
                    request.workflow_id,
                    FLOW_VERSION,
                    "",
                    int(time.time()),
                ),
            )
            if not inserted.rowcount:
                raise ClientError("此运行编号已使用，已阻止重复执行。")
        _execute(hub, request, result, progress, on_step, before_open)
        result.elapsed = time.monotonic() - started
        try:
            _record_result(root, result)
        except (sqlite3.Error, OSError):
            result.detail += " 本地历史未能保存，请核实磁盘状态。"
        return result


def _execute(hub, request, result, progress, on_step, before_open):
    phase = "prepare"
    waiting = False
    returned = False

    def begin(step):
        nonlocal phase
        # A failed ownership check on entry can still run the close handler.
        # Preserve the phase where that error occurred.
        if step != "close":
            phase = step
        on_step(step)
        progress(_PROGRESS[step])

    def allowed():
        nonlocal waiting
        waiting = not before_open()
        return not waiting

    try:
        begin("prepare")
        with hub.operation(), storage.writing(hub.data_dir) as db:
            plugin = bundle.active(hub.data_dir)
            db.execute(
                "UPDATE workflow_runs SET package_digest=? WHERE run_id=? AND outcome='running'",
                (plugin.digest, request.run_id),
            )
        begin("authorize")
        with hub.preview_session(
            request.code,
            plugin.path,
            expected_team=request.expected_team or None,
            before_open=allowed,
            on_open=lambda: begin("open"),
            on_close=lambda: begin("close"),
        ) as port:
            try:
                begin("connect")

                def guard():
                    hub.check_preview(request.code, port)

                response = transport.dispatch(
                    port,
                    request.payload(),
                    guard,
                    on_send=lambda: begin("execute"),
                    version_name=plugin.version_name,
                )
                begin("verify")
                result.fields = verify(request, response)
                result.outcome = "previewed"
                result.detail = "两个字段均已核对，未提交。"
            except transport.Unconfirmed as exc:
                result.outcome, result.detail = "unknown", str(exc)
                if isinstance(exc, _Mismatch):
                    result.failed_step, result.error_code = "verify", "MISMATCH"
                else:
                    result.failed_step, result.error_code = "execute", "UNCONFIRMED"
            except ClientError as exc:
                result.detail = str(exc)
                if phase == "connect":
                    result.failed_step, result.error_code = phase, "CONNECT"
                else:
                    # A correlated plugin rejection is an execution failure.
                    result.failed_step, result.error_code = "execute", "EXECUTION"
            except Exception:
                result.outcome, result.detail = "unknown", "未能核对插件返回的结果。"
                result.failed_step, result.error_code = phase, "UNCONFIRMED"
            finally:
                returned = True
    except Exception as exc:
        safe = str(exc) if isinstance(exc, ClientError) else "操作未完成，请检查 Hubstudio 和本机文件。"
        if returned:
            result.cleanup = safe
            if not result.failed_step:
                result.failed_step, result.error_code = "close", "CLEANUP"
        else:
            result.detail = safe
            if isinstance(exc, LaunchStopped) and phase == "authorize":
                result.outcome = "cancelled" if exc.cancelled else "failed"
                result.failed_step = "resources" if waiting or not exc.cancelled else phase
                result.error_code = "CANCELLED" if exc.cancelled else "RESOURCE_TIMEOUT"
            else:
                result.failed_step = phase
                result.error_code = {"prepare": "BUNDLE", "authorize": "AUTHORIZATION", "open": "OPEN"}[
                    phase
                ]
            if request.code in storage.holds(hub.data_dir):
                result.cleanup = "请在 Hubstudio 核实环境状态，再刷新列表。"
