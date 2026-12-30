"""Local-only authentication, scope and browser ownership checks."""

import sys
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Lock, RLock
from uuid import uuid4

import psutil
from filelock import FileLock, Timeout

from .. import storage
from ..storage import ClientError, Hold
from .api import (
    ENVIRONMENT_PAGE_SIZE,
    EnvironmentDetails,
    HubError,
    LocalAPI,
    Row,
    Status,
    check_refresh_cancelled,
)
from .api import EnvironmentPage as EnvironmentPage
from .api import RefreshCancelled as RefreshCancelled


def process_identity(pid: int | None, marker: str) -> float | None:
    """A profile identifier or a debugging port alone cannot identify a launch."""
    if not pid:
        return None
    try:
        process = psutil.Process(pid)
        argv = process.cmdline()
        if marker in argv and not any(s.startswith("--type=") for s in argv) and process.is_running():
            return process.create_time()
    except (psutil.Error, OSError):
        pass
    return None


def _original_process_exited(hold: Hold) -> bool:
    if not hold.pid:
        return False
    try:
        created = psutil.Process(hold.pid).create_time()
    except psutil.NoSuchProcess:
        return True
    except (psutil.Error, OSError):
        return False
    return hold.created is not None and created != hold.created


def _listening(conn, port: int) -> bool:
    return (
        conn.status == psutil.CONN_LISTEN
        and conn.laddr.port == port
        and conn.laddr.ip in ("127.0.0.1", "::1")
    )


def _mac_listener(port: int, hold: Hold) -> int | None:
    """macOS denies system-wide socket queries to ordinary users."""
    try:
        if hold.pid:
            pid = hold.pid
        else:
            # When Hubstudio omits PID, only inspect sockets for the unique
            # main process bearing this launch's random marker.
            matches = [pid for pid in psutil.pids() if process_identity(pid, hold.marker) is not None]
            if len(matches) != 1:
                return None
            pid = matches[0]
        created = process_identity(pid, hold.marker)
        if created is None or (hold.created is not None and created != hold.created):
            return None
        sockets = psutil.Process(pid).net_connections(kind="tcp")
        if (
            any(_listening(conn, port) for conn in sockets)
            and process_identity(pid, hold.marker) == created
        ):
            return pid
    except (psutil.Error, OSError):
        pass
    return None


def local_listener(port: int | None, hold: Hold | None = None) -> int | None:
    """Prove socket ownership before making any local debugger request."""
    if not port or port < 1 or port > 65535:
        return None
    try:
        pids = {conn.pid for conn in psutil.net_connections(kind="tcp") if _listening(conn, port)}
    except (psutil.AccessDenied, PermissionError):
        if sys.platform == "darwin" and hold:
            return _mac_listener(port, hold)
        return None
    except (psutil.Error, OSError):
        return None
    return pids.pop() if len(pids) == 1 else None


class _WaitForResources(Exception):
    """May only be raised before any start request has been sent."""


class Environments:
    """Share one controller across workers. Keep browser execution outside control locks."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._control = RLock()
        self._registry = Lock()
        self._running: set[str] = set()
        self._lease = FileLock(data_dir / "workflow.lock", thread_local=False, timeout=0)
        # Only Hubstudio's current login determines the visible environments.
        # In particular, never send credentials from previous manual settings.
        self.api = LocalAPI()
        self._loaded = False
        self.names: dict[str, str] = {}
        # Never persist debugging endpoints. No fallback after a restart.
        self._ports: dict[str, int] = {}

    @contextmanager
    def workflow(self, code: str):
        """One process owns the batch. Workers reserve distinct environments."""
        with self._registry:
            if code in self._running:
                raise ClientError("此环境已有工作流正在运行，请等待完成。")
            try:
                self._lease.acquire()
            except Timeout:
                raise ClientError("已有其他客户端正在运行工作流。") from None
            self._running.add(code)
        try:
            yield
        finally:
            with self._registry:
                self._running.remove(code)
                self._lease.release()

    @contextmanager
    def operation(self):
        """Queue local workers before attempting the inter-process updater lock."""
        with self._control, storage.operation(self.data_dir):
            yield

    def _ours(self, hold: Hold, status: Status) -> bool:
        if hold.state != "OWNED" or hold.created is None:
            return False
        pid = status.pid or local_listener(self._ports.get(hold.marker), hold)
        return hold.pid == pid and process_identity(pid, hold.marker) == hold.created

    def _release(self, hold: Hold):
        self._ports.pop(hold.marker, None)
        storage.release(self.data_dir, hold)

    def _load_names(self, *, progress=None, cancel=None, preview=None, display_only=False):
        self.names = self.api.list_environments(
            progress=progress, cancel=cancel, preview=preview, display_only=display_only
        )
        self._loaded = True

    def refresh(
        self,
        *,
        reload=False,
        manual=False,
        progress: Callable[[str], None] | None = None,
        cancel: Callable[[], bool] | None = None,
        preview: Callable[[list[Row]], None] | None = None,
        display_only=False,
        reconcile=True,
    ) -> list[Row]:
        with self._control:
            previous = self.names, self._loaded, self.api.groups, self.api.details
            try:
                return self._refresh(
                    reload=reload,
                    manual=manual,
                    progress=progress,
                    cancel=cancel,
                    preview=preview,
                    display_only=display_only,
                    reconcile=reconcile,
                )
            except Exception:
                # The GUI still displays the last successful snapshot. Keep its
                # team binding for any exact operation queued during the refresh.
                self.names, self._loaded, self.api.groups, self.api.details = previous
                raise

    def _refresh(
        self, *, reload, manual, progress, cancel, preview, display_only, reconcile
    ) -> list[Row]:
        check_refresh_cancelled(cancel)
        if reload or manual or not self._loaded:
            self._load_names(
                progress=progress, cancel=cancel, preview=preview, display_only=display_only
            )
        held = storage.holds(self.data_dir)
        if progress is not None:
            progress("正在读取 Hubstudio 浏览器状态…")
        # Waiting for Local API must not prevent login or an idle update.
        if display_only:
            statuses = self.api.display_statuses(self.names, held, cancel=cancel)
        else:
            statuses = self.api.statuses(self.names, cancel=cancel)
        check_refresh_cancelled(cancel)
        if not held or not reconcile:
            return [
                self._classify(code, statuses[code], held.get(code), manual, reconcile=reconcile)
                for code in self.names
            ]
        with storage.operation(self.data_dir):
            if storage.holds(self.data_dir) != held:
                raise ClientError("环境占用已变化，请刷新后重试。")
            return [self._classify(code, statuses[code], held.get(code), manual) for code in self.names]

    def environment_page(
        self,
        page: int = 1,
        *,
        field: str = "name",
        query: str = "",
        group: str | None = None,
        manual=False,
        cancel: Callable[[], bool] | None = None,
        reconcile=True,
    ) -> EnvironmentPage:
        """Read one authorized directory page without replacing whole-directory caches."""
        with self._control:
            result = self.api.environment_page(
                page, field=field, query=query, group=group, cancel=cancel
            )
            return self._refresh_environment_page(
                result, manual=manual, cancel=cancel, reconcile=reconcile
            )

    def refresh_environment_page(
        self, result: EnvironmentPage, *, cancel: Callable[[], bool] | None = None, reconcile=True
    ) -> EnvironmentPage:
        """Refresh the visible page's browser states without re-querying its metadata."""
        with self._control:
            return self._refresh_environment_page(
                result, manual=False, cancel=cancel, reconcile=reconcile
            )

    def _refresh_environment_page(self, result: EnvironmentPage, *, manual, cancel, reconcile):
        check_refresh_cancelled(cancel)
        if result.size != ENVIRONMENT_PAGE_SIZE or len(result.rows) > ENVIRONMENT_PAGE_SIZE:
            raise ClientError("环境分页结果无效，请重新查找。")
        stored = storage.holds(self.data_dir)
        held = {row.code: stored.get(row.code) for row in result.rows}
        statuses = self.api.statuses(held, cancel=cancel, expected_team=result.team)
        check_refresh_cancelled(cancel)

        def classify():
            return replace(
                result,
                rows=[
                    self._classify(
                        row.code,
                        statuses[row.code],
                        held[row.code],
                        manual,
                        reconcile=reconcile,
                        entry=row,
                        expected_team=result.team,
                    )
                    for row in result.rows
                ],
            )

        if not reconcile or not any(held.values()):
            return classify()
        with storage.operation(self.data_dir):
            current = storage.holds(self.data_dir)
            if any(current.get(code) != hold for code, hold in held.items()):
                raise ClientError("环境占用已变化，请刷新后重试。")
            return classify()

    def _classify(
        self,
        code: str,
        status: Status,
        hold: Hold | None,
        manual: bool,
        *,
        reconcile=True,
        entry: Row | None = None,
        expected_team: str | None = None,
    ) -> Row:
        name = entry.name if entry is not None else self.names.get(code, code)
        group = self.api.groups.get(code, "") if expected_team is None else expected_team
        details = (
            entry.details if entry is not None else self.api.details.get(code, EnvironmentDetails())
        )

        def row(state, reason, action=""):
            return Row(
                code, name, state, reason, action, details, team=group if entry is not None else ""
            )

        if hold and group and hold.group_code and group != hold.group_code:
            return row("需检查", "请在 Hubstudio 切回原团队后刷新")
        if hold and not reconcile:
            if status.code == self.api.config.opened and status.pid and self._ours(hold, status):
                return row("已打开", "环境由当前工作流保管")
            return row("需检查", "环境由当前工作流保管，等待核对浏览器状态")
        if status.code == self.api.config.closed and not status.pid:
            if hold and (hold.state in ("OWNED", "CLOSING") or manual):
                self._release(hold)
                hold = None
            if not hold:
                return row("已关闭", "可在本机打开", "打开")
        if hold:
            if status.code == self.api.config.opened and self._ours(hold, status):
                return row("已打开", "由本客户端打开", "关闭")
            # A restart loses the ephemeral port map. If HubStudio omits the
            # PID, preserve the original process for resume_port to revalidate.
            # This is not sufficient evidence to connect or offer a close action.
            if (
                status.code == self.api.config.opened
                and status.pid is None
                and hold.state == "OWNED"
                and hold.marker
                and hold.marker not in self._ports
                and hold.pid
                and hold.created is not None
                and process_identity(hold.pid, hold.marker) == hold.created
            ):
                return row("需检查", "原进程仍在运行，请从原任务继续核对浏览器连接")
            if hold.state != "CHECK":
                storage.set_hold(self.data_dir, replace(hold, state="CHECK"))
            return row("需检查", "请在 Hubstudio 核实关闭后手动刷新")
        if status.code == self.api.config.opened:
            return row("使用中", "由其他会话打开")
        if status.code in ("1", "2"):
            return row("启动中" if status.code == "1" else "关闭中", "等待 Hubstudio 确认")
        return row("未知", "请在 Hubstudio 核实环境状态后刷新")

    def resume_port(self, hold: Hold, recover: Callable[[], int], expected_team: str = "") -> int:
        """Revalidate this launch only. Never classify, release, start or stop a browser."""
        code = hold.container_code
        with self._control:
            if hold.state != "OWNED" or not hold.marker or not hold.pid or hold.created is None:
                raise ClientError("无法确认原任务的浏览器归属，请先核对原实例。")
            if expected_team and hold.group_code and expected_team != hold.group_code:
                raise ClientError("Hubstudio 团队已切换，请核实后刷新。")
            expected = hold.group_code or expected_team or self.api.groups.get(code, "")
            name, group = self.api.environment(code, expected, resume=True)
            self.names[code], self.api.groups[code] = name, group
            status = self.api.statuses([code], expected_team=group)[code]
            if status.code in ("1", "2"):
                raise ClientError("原环境正在启动或关闭，请等待状态稳定后从原任务继续。")
            if status.code == self.api.config.closed:
                raise ClientError("原浏览器已关闭，请先核对上次操作和原环境，未重新打开。")
            if status.code != self.api.config.opened:
                raise ClientError("HubStudio 未能确认原环境的运行状态，请检查本地 API 后重试。")
            if status.pid is not None and status.pid != hold.pid:
                raise ClientError("原环境进程已变化，禁止连接其他实例。")
            if storage.holds(self.data_dir).get(code) != hold:
                raise ClientError("原环境占用已变化，请核对原任务后再试。")

        # Discovery may wait for a local browser endpoint. Don't block other
        # workers or retain the updater lock, and recheck before adopting it.
        port = recover()
        with self.operation():
            if (
                storage.holds(self.data_dir).get(code) != hold
                or self.api.groups.get(code) != group
                or local_listener(port, hold) != hold.pid
                or process_identity(hold.pid, hold.marker) != hold.created
            ):
                raise ClientError("原环境归属或浏览器连接已变化，已停止续跑。")
            self._ports[hold.marker] = port
        return port

    def refresh_hold(
        self, code: str, *, expected_team: str = "", expected: Hold | None = None
    ) -> Hold | None:
        """Reconcile a single current task hold without loading the team directory."""
        with self._control:
            hold = storage.holds(self.data_dir).get(code)
            if not hold:
                return None
            if expected is not None and expected != hold:
                raise ClientError("环境占用已变化，请刷新后重试。")
            if expected_team and hold.group_code and expected_team != hold.group_code:
                raise ClientError("Hubstudio 团队已切换，请核实后刷新。")
            self.api.groups[code] = self.api.authorize_environment(
                code, hold.group_code or expected_team
            )
            status = self.api.statuses([code])[code]
            with storage.operation(self.data_dir):
                if storage.holds(self.data_dir).get(code) != hold:
                    raise ClientError("环境占用已变化，请刷新后重试。")
                self._classify(code, status, hold, False)
                return storage.holds(self.data_dir).get(code)

    def reconcile_offpage_holds(self, visible_codes: set[str]):
        """Verify closed local browsers when their environments are on another page."""
        for code, hold in storage.holds(self.data_dir).items():
            if code in visible_codes or hold.state not in ("OWNED", "CLOSING"):
                continue
            if not hold.pid or psutil.pid_exists(hold.pid):
                continue
            try:
                self.refresh_hold(code, expected_team=hold.group_code, expected=hold)
            except ClientError:
                # An off-page environment may belong to a different current team.
                continue

    def reconcile_holds_for_update(self) -> None:
        """Release confirmed closed instances while the updater holds workflow.lock."""
        for code, hold in storage.holds(self.data_dir).items():
            # A launch with no confirmed process may still be starting in HubStudio.
            if hold.state not in ("OWNED", "CLOSING", "CHECK") or not _original_process_exited(hold):
                continue
            try:
                team = self.api.authorize_environment(code, hold.group_code)
                status = self.api.statuses([code], expected_team=team)[code]
                if status.code != self.api.config.closed or status.pid:
                    continue
                with storage.operation(self.data_dir):
                    if storage.holds(self.data_dir).get(code) == hold and _original_process_exited(hold):
                        self._release(hold)
            except ClientError:
                # Keep the hold when the team, status, or local ownership cannot be verified.
                continue

    @contextmanager
    def _authorized_operation(self, code: str, *, closing: bool, expected_team: str | None = None):
        # Fetch the current grant outside the lock. Recheck the hold and update
        # marker under the lock before making any request that changes state.
        with storage.operation(self.data_dir):
            hold = storage.holds(self.data_dir).get(code)
            if closing and (not hold or hold.state != "OWNED"):
                raise ClientError("无法确认本次启动的实例，已阻止关闭。")
            if not closing and hold:
                raise ClientError("此环境已有占用记录，请先刷新。")
        if hold:
            expected = hold.group_code
        else:
            expected = self.api.groups.get(code, "") if expected_team is None else expected_team
        self.api.groups[code] = self.api.authorize_environment(code, expected)
        with storage.operation(self.data_dir):
            if storage.holds(self.data_dir).get(code) != hold:
                raise ClientError("环境占用已变化，请刷新后重试。")
            yield hold

    def open(self, code: str, *, expected_team: str | None = None) -> str:
        hold, _ = self._open(code, expected_team=expected_team)
        return (
            "环境已打开。" if hold else "已发送打开请求，未能确认进程归属。请在 Hubstudio 核实并关闭。"
        )

    @contextmanager
    def preview_session(
        self,
        code: str,
        extension: Path,
        *,
        expected_team: str | None = None,
        before_open: Callable[[], bool] = lambda: True,
        on_open: Callable[[], None] = lambda: None,
        on_close: Callable[[], None] = lambda: None,
    ):
        """A single local preview. Never attach to an already running profile."""
        extension = extension.resolve()
        if (
            not (extension / "manifest.json").is_file()
            or str(extension).startswith(("\\\\", "//"))
            or any(char in str(extension) for char in ',"\r\n')
        ):
            raise ClientError("需要单个有效的本机扩展目录。")
        while True:
            try:
                hold, port = self._open(
                    code,
                    extension=extension,
                    expected_team=expected_team,
                    before_open=before_open,
                    on_open=on_open,
                )
                break
            except _WaitForResources:
                # Poll only local resources while waiting, outside both locks.
                # Recheck the grant and availability once more before launch.
                while True:
                    time.sleep(1)
                    if before_open():
                        break
        if not hold:
            raise ClientError("未能确认试跑环境的进程归属，请在 Hubstudio 核实。")
        try:
            self.check_preview(code, port, expected=hold)
            yield port
        finally:
            try:
                on_close()
            finally:
                self.close(code, expected=hold)
            if code in storage.holds(self.data_dir):
                raise ClientError("试跑结束后未能确认环境已关闭。")

    def check_preview(self, code: str, port: int | None, *, expected: Hold | None = None):
        hold = storage.holds(self.data_dir).get(code)
        status = self.api.statuses([code])[code]
        if (
            not hold
            or (expected and hold != expected)
            or (hold.group_code and self.api.groups.get(code) not in ("", hold.group_code))
            or status.code != self.api.config.opened
            or not self._ours(hold, status)
            or not port
            or local_listener(port, hold) != hold.pid
        ):
            raise ClientError("无法确认本次浏览器的本机连接，已阻止试跑。")

    def _open(
        self,
        code: str,
        *,
        extension: Path | None = None,
        expected_team: str | None = None,
        before_open: Callable[[], bool] = lambda: True,
        on_open: Callable[[], None] = lambda: None,
    ) -> tuple[Hold | None, int | None]:
        root = self.data_dir
        with self._control, self._authorized_operation(code, closing=False, expected_team=expected_team):
            hold = Hold(self.api.groups.get(code, ""), code, f"--auto-magic-instance={uuid4().hex}")
            storage.set_hold(root, hold)
            try:
                before = self.api.statuses([code])[code]
                if before.code != self.api.config.closed or before.pid:
                    raise ClientError("环境正在使用或状态未知，已取消启动。")
                if not before_open():
                    raise _WaitForResources
                on_open()
            except Exception:
                # No start request has been made yet.
                storage.release(root, hold)
                raise
            try:
                port = self.api.start(code, hold.marker, extension=extension)
            except HubError:
                storage.set_hold(root, replace(hold, state="CHECK"))
                # A timeout does not imply the start failed. Never repeat it.
                try:
                    after = self.api.statuses([code])[code]
                    if extension is not None:
                        # If a late launch can be proved, the preview caller will
                        # refuse CDP and close only this instance in its finally.
                        for _ in range(8):
                            if after.code != "1":
                                break
                            after = self.api.statuses([code])[code]
                        if after.code == self.api.config.opened:
                            created = process_identity(after.pid, hold.marker)
                            if created is not None:
                                owned = replace(hold, state="OWNED", pid=after.pid, created=created)
                                storage.set_hold(root, owned)
                                return owned, None
                except HubError:
                    pass
                raise
            # Only repeat the paced status query, never /start. Some kernels
            # acknowledge the request several seconds before creating the process.
            for _ in range(8):
                after = self.api.statuses([code])[code]
                if after.code == self.api.config.opened:
                    pid = after.pid or local_listener(port, hold)
                    created = process_identity(pid, hold.marker)
                    if created is not None:
                        if after.pid is None and port:
                            self._ports[hold.marker] = port
                        owned = replace(hold, state="OWNED", pid=pid, created=created)
                        storage.set_hold(root, owned)
                        return owned, port
                    if pid or not port:
                        break
                elif after.code != "1":
                    break
            storage.set_hold(root, replace(hold, state="CHECK"))
            return None, None

    def close(self, code: str, *, expected: Hold | None = None) -> str:
        root = self.data_dir
        with self._control, self._authorized_operation(code, closing=True) as hold:
            if expected is not None and hold != expected:
                raise ClientError("试跑占用已变化，请在 Hubstudio 核实。")
            before = self.api.statuses([code])[code]
            if before.code != self.api.config.opened or not self._ours(hold, before):
                storage.set_hold(root, replace(hold, state="CHECK"))
                raise ClientError("环境归属发生变化，已阻止关闭。请在 Hubstudio 核实。")
            storage.set_hold(root, replace(hold, state="CLOSING"))
            try:
                # Recheck the process after any rate-limit wait.
                self.api.stop(code, guard=lambda: self._ours(hold, before))
                for _ in range(8):
                    after = self.api.statuses([code])[code]
                    if after.code == self.api.config.closed or after.code != "2":
                        break
            except HubError:
                storage.set_hold(root, replace(hold, state="CHECK"))
                raise
            if after.code != self.api.config.closed or after.pid:
                storage.set_hold(root, replace(hold, state="CHECK"))
                return "尚未确认关闭，请在 Hubstudio 核实后刷新。"
            self._release(hold)
            return "环境已关闭。"
