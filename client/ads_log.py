"""Local, per-attempt diagnostics. Only fixed codes cross the storage boundary."""

import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

from contracts.ads_catalog import ADS_CONTROLS, WORKFLOW_ID

from . import ads_api, ads_flow, storage
from .google_login import waiting_for_controls
from .tasks import journal
from .workflows.transport import Unconfirmed

logger = logging.getLogger(__name__)
# The batch pool can dispatch 32 independent runs to the same SQLite file.
# Serialize only the short log transactions, never the operation being measured.
_write_lock = Lock()

MAIL_STEPS = {
    "gmail.entry": "进入 Gmail",
    "gmail.language": "核对邮箱与显示语言",
    "gmail.settings": "打开 Gmail 设置",
    "gmail.save": "保存 Gmail 语言",
    "gmail.menu": "打开 Google 应用菜单",
    "gmail.ads": "选择 Google Ads",
    "gmail.tab": "等待 Ads 标签页",
}
OPERATIONS = {
    **MAIL_STEPS,
    "hub.provision": "准备新环境",
    "hub.lookup": "检查已有环境",
    "hub.account": "核对 Gmail 关联资料",
    "hub.create": "创建 HubStudio 环境",
    "hub.verify": "核对环境、代理和分组",
    "hub.bind": "关联并复核 Gmail",
    "hub.ready": "已核对环境和 Gmail",
    "hub.manual": "环境已核对，需手动登录",
    "extension.verify": "校验扩展包",
    "browser.resume": "复核原浏览器归属",
    "browser.open": "核对授权并启动浏览器",
    "browser.close": "关闭浏览器并核实释放",
    "extension.connect": "连接扩展",
    "extension.disconnect": "断开扩展连接",
    "start": "进入工作流",
    "recover-intro": "只读核对原 Ads 商家资料页",
    "login.read": "识别 Google 登录页",
    "login.credentials": "核对登录资料",
    "login.submit": "执行 Google 登录步骤",
    "login.pause": "暂停 Google 登录",
    "page.read": "读取 Ads 页面",
    "page.advance": "执行 Ads 页面动作",
    "page.confirm": "核对上一步的页面结果",
    "page.select-account": "选择 Ads 账号",
    "policy": "打开验证页",
    "refresh": "刷新审核状态",
    "api.users": "核对 Ads 管理员权限",
    "api.open": "打开 Cloud 页面",
    "api.read": "核对 Cloud 状态",
    "api.prepare": "准备新项目",
    "api.create": "创建 Cloud 项目",
    "api.enable": "启用 Ads API",
    "api.apply": "申请 Explorer 权限",
    "finish": "执行结果",
}
LOGIN_STEPS = {
    "chooser": "选择账号",
    "identifier": "邮箱",
    "password": "密码",
    "authenticator": "选择身份验证器",
    "totp": "动态验证码",
}
LOGIN_REASONS = {
    "account-missing": "未识别到可核对的邮箱",
    "account-mismatch": "页面邮箱、账号标签或任务邮箱不一致",
    "account-ambiguous": "存在多个账号标识",
    "security-check": "页面出现安全验证或弹窗",
    "page-warning": "Google 页面显示输入错误或警告",
    "choice-unavailable": "没有唯一可用的选项",
    "control-missing": "缺少输入框或下一步按钮",
    "control-ambiguous": "输入框或下一步按钮不唯一",
    "control-disabled": "输入框或下一步按钮不可用",
    "existing-value": "输入框已有内容，已阻止覆盖",
    "field-changed": "填写后控件或内容发生变化",
    "invalid-entry": "本步输入格式无效",
    "unsupported-page": "当前登录页面需要人工处理",
    "page-changed": "登录文档或步骤已变化",
    "login-context": "无法确认登录标签页归属",
    "login-unconfirmed": "未收到可核对的登录结果",
    "credentials-unavailable": "无法取得匹配的登录资料",
    "authenticator-unavailable": "验证器资料不可用",
    "password-unavailable": "密码资料不可用",
    "transition-timeout": "等待登录页面切换超时",
    "login-timeout": "Google 登录等待超时",
    "stopped": "已请求暂停",
}
DETAILS = {
    *LOGIN_STEPS,
    *journal.STEPS,
    *ads_flow.KNOWN_STAGES,
    *ads_flow.ACTIONS_BY_ID,
    *ADS_CONTROLS,
    "create",
    "resume",
    "check",
    "library",
    "metrics",
    "overview",
}
OUTCOMES = {
    **journal.OUTCOMES,
    "ok": "完成",
    "ready": "已就绪",
    "done": "登录完成",
    "loading": "等待加载",
    "waiting": "等待页面就绪",
    "manual": "需人工处理",
    "sign-in": "需要登录",
    "submitted": "已提交，等待页面结果",
    "changed": "页面动作已执行",
    "interrupted": "执行中断",
    "observed": "已记录",
    "opened": "已打开",
    "admin": "管理员已确认",
    "prepared": "已填写",
    "clicked": "已点击，等待回读",
    "blank": "空白",
    "enabled": "已启用",
    "disabled": "未启用",
    "eligible": "可申请",
    "approved": "已获批",
    "denied": "未获批",
    "pending": "审核中",
    "test": "仅测试",
}
REASONS = {
    **LOGIN_REASONS,
    **ads_api.ERRORS,
    **ads_flow.ERRORS,
    "connection": "连接或操作结果未确认",
    "client": "客户端检查未通过",
    "internal": "执行时发生异常",
    "unexpected": "未识别的返回结果",
}


def reason_text(operation, reason):
    if operation.startswith("login.") and reason in LOGIN_REASONS:
        return LOGIN_REASONS[reason]
    if operation.startswith("api.") and reason in ads_api.ERRORS:
        return ads_api.ERRORS[reason]
    return REASONS.get(reason, "未识别的原因")


def _code(value, allowed, default=""):
    return value if isinstance(value, str) and value in allowed else default


@dataclass
class _Step:
    detail: str = ""
    outcome: str = "ok"
    reason: str = ""

    def observe(self, operation, reply, *, mode=""):
        if not isinstance(reply, dict):
            self.outcome, self.reason = "unknown", "unexpected"
            return
        state = reply.get("state")
        error = reply.get("error")
        if operation.startswith("page."):
            self.detail = self.detail or _code(reply.get("stage"), ads_flow.KNOWN_STAGES)
        if operation.startswith("login."):
            self.detail = self.detail or reply.get("step") or _code(state, LOGIN_STEPS)
            self.outcome = "ready" if _code(state, LOGIN_STEPS) else state
            if operation == "login.read" and waiting_for_controls(reply):
                self.outcome = "waiting"
            self.reason = _code(reply.get("reason"), LOGIN_REASONS)
        elif operation == "page.read" and ads_flow.waiting_for_signup(reply, mode):
            self.outcome = "waiting"
        elif operation == "recover-intro" and error in (
            "recovery-page-missing",
            "page-unavailable",
            "identity-missing",
        ):
            self.outcome, self.reason = "waiting", error
        elif error:
            self.outcome = "sign-in" if error == "sign-in" else "failed"
            if error != "sign-in":
                self.reason = _code(error, ads_flow.ERRORS, "unexpected")
        elif operation.startswith("api."):
            if _code(state, ads_api.ERRORS):
                self.outcome, self.reason = "manual", state
            else:
                self.outcome = state
        elif operation.startswith("page."):
            self.reason = _code(reply.get("reason"), ads_flow.ERRORS)
            if reply.get("manualVerification"):
                self.outcome = "manual"
            elif reply.get("changed") is True:
                self.outcome = "changed"
            elif reply.get("stage") in ("loading", "unknown"):
                self.outcome = reply["stage"]
            elif operation == "page.advance" or not self.detail:
                self.outcome = "unknown"


class RunLog:
    def __init__(self, root: Path, run_id: str):
        self.root = root
        self.run_id = run_id
        self.login_problem = ""

    def _write(self, query, args):
        try:
            with _write_lock, storage.writing(self.root) as db:
                # A busy diagnostic sink must not consume the login transition timeout.
                db.execute("PRAGMA busy_timeout=100")
                return db.execute(query, args).lastrowid
        except (OSError, sqlite3.Error):
            logger.warning("ads_step_log_unavailable", extra={"run_id": self.run_id})
            return None

    def note(self, operation, detail="", outcome="observed", reason="", *, started=None, duration=None):
        return self._write(
            """INSERT INTO ads_step_log(run_id,started,operation,detail,outcome,reason,duration_ms)
               VALUES (?,?,?,?,?,?,?)""",
            (
                self.run_id,
                (started or datetime.now(UTC)).isoformat(),
                _code(operation, OPERATIONS),
                _code(detail, DETAILS),
                _code(outcome, OUTCOMES, "unknown"),
                _code(reason, REASONS),
                duration,
            ),
        )

    def login_paused(self, step, reason):
        self.login_problem = _code(reason, LOGIN_REASONS, "login-unconfirmed")
        self.note("login.pause", step, "paused", self.login_problem)

    def confirmed(self, action):
        detail = action.removeprefix("nav:").split(":", 1)[0]
        self.note("page.confirm", detail, "ok")

    @contextmanager
    def step(self, operation, detail=""):
        row = self.note(operation, detail, "running")
        started = time.monotonic()
        result = _Step(detail)
        try:
            yield result
        except BaseException as exc:
            result.outcome = "failed"
            if isinstance(exc, Unconfirmed):
                result.outcome, result.reason = "unknown", "connection"
            elif isinstance(exc, storage.ClientError):
                result.reason = "client"
            elif isinstance(exc, (KeyboardInterrupt, SystemExit)):
                result.outcome = "interrupted"
            else:
                result.reason = "internal"
            raise
        finally:
            if row is not None:
                self._write(
                    """UPDATE ads_step_log SET detail=?,outcome=?,reason=?,duration_ms=?
                       WHERE id=? AND run_id=?""",
                    (
                        _code(result.detail, DETAILS),
                        _code(result.outcome, OUTCOMES, "unknown"),
                        _code(result.reason, REASONS),
                        round((time.monotonic() - started) * 1000),
                        row,
                        self.run_id,
                    ),
                )

    def mail_steps(self, steps, started, elapsed, result):
        if not isinstance(steps, list):
            return
        # The extension reports relative timings for the steps inside one start call.
        entries = []
        for step in steps[:12]:
            if not isinstance(step, dict) or not _code(step.get("name"), MAIL_STEPS):
                return
            offset = step.get("offset")
            if type(offset) is not int or not 0 <= offset <= elapsed:
                return
            entries.append((step["name"], offset))
        for index, (operation, offset) in enumerate(entries):
            last = index == len(entries) - 1
            end = elapsed if last else entries[index + 1][1]
            self.note(
                operation,
                outcome=result.outcome if last else "ok",
                reason=result.reason if last else "",
                started=started + timedelta(milliseconds=offset),
                duration=max(0, end - offset),
            )


class LoggedBridge:
    """Time individual browser commands, including the reads and writes inside Google login."""

    def __init__(self, bridge, log: RunLog):
        self.bridge = bridge
        self.log = log

    def send(self, op, **data):
        operation, detail = op, ""
        mode = ""
        if op == "page":
            request = data["request"]
            mode = request.get("mode", "")
            operation = "page." + request["action"]
            detail = request.get("actionId") or request.get("operation", {}).get("control")
            detail = detail or request.get("expectedStage", "")
        elif op in ("login", "api"):
            operation = op + "." + data["action"]
            detail = data.get("step") or data.get("screen", "")
        elif op == "start":
            detail = data.get("mode", "")
        with self.log.step(operation, detail) as step:
            started = datetime.now(UTC)
            start = time.monotonic()
            reply = self.bridge.send(op, **data)
            step.observe(operation, reply, mode=mode)
            if op == "start" and isinstance(reply, dict) and reply.get("mailSteps"):
                elapsed = round((time.monotonic() - start) * 1000)
                self.log.mail_steps(reply["mailSteps"], started, elapsed, step)
            return reply


def recent_runs(root: Path, owner: str):
    """Follow the latest progress so a queued batch tail cannot hide a running row."""
    with closing(storage._read(root)) as db:
        return db.execute(
            """SELECT t.run_id, t.row_number, t.container_code,
                      json_extract(e.body, '$.occurred_at') AS started
               FROM tasks t JOIN task_events e ON e.run_id=t.run_id AND e.sequence=1
               JOIN task_events latest ON latest.run_id=t.run_id AND latest.sequence=t.latest
               WHERE t.owner=? AND json_extract(e.body, '$.workflow_id')=?
               ORDER BY latest.rowid DESC LIMIT 100""",
            (owner, WORKFLOW_ID),
        ).fetchall()


def entries(root: Path, run_id: str, owner: str):
    with closing(storage._read(root)) as db:
        return db.execute(
            """SELECT l.* FROM ads_step_log l JOIN tasks t USING(run_id)
               WHERE l.run_id=? AND t.owner=? ORDER BY l.id""",
            (run_id, owner),
        ).fetchall()
