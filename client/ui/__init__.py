"""Desktop controller. HTTP, credential vault and process calls run off the UI thread."""

import random
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from contracts.tasks import Runtime

from .. import reporting, storage, updater, workflows
from ..hubstudio import EnvironmentPage, Environments, RefreshCancelled
from ..hubstudio.api import Row
from ..storage import ClientError
from ..tasks import journal, sheets
from ..tasks.dispatcher import Dispatcher
from ..tasks.resources import Monitor
from .ads import AdsView
from .tasks import BatchView, show_timeline
from .views import Desktop, Page
from .workflow import WorkflowView

_ENVIRONMENT_ID = re.compile(r"[1-9][0-9]{0,31}")


class Window(Desktop):
    finished = Signal(str, object, str)
    progress_text = Signal(str)
    workflow_progress = Signal(str)
    task_event = Signal(object)

    def __init__(self, data_dir: Path, *, preview=False):
        self.data_dir = data_dir
        self.profile = storage.profile(data_dir)
        self.hub = Environments(data_dir)
        super().__init__(self.profile, preview=preview)
        self.workers = ThreadPoolExecutor(max_workers=5, thread_name_prefix="client")
        self._active = set()
        self._pending_auth = None
        self._stopping = False
        self._retry = 15
        self._offline = False
        self._rows: list[Row] = []
        self._environment_page: EnvironmentPage | None = None
        self._environment_page_number = 1
        self._loaded_query: tuple[int, str, str, str | None] | None = None
        self._query_pending = False
        self._picker_request = None
        self._picker_generation = 0
        self._picker_cancel = Event()
        self.workflow: WorkflowView | None = None
        self.ads: AdsView | None = None
        self.batch: BatchView | None = None
        self.dispatcher: Dispatcher | None = None
        self.monitor = Monitor()
        self.limit = journal.DEFAULT_LIMIT
        self._single = False
        self._task_retry = 0.0
        self._hub_ready = False
        self._last_hub_error = ""
        self._next_list_load = 0.0
        self._next_hold_check = 0.0
        self._pending_action: Row | None = None
        self._id_action: tuple[str, str] | None = None
        self._manual_pending = False
        self._manual_refresh = False
        self._refreshing_list = False
        self._refresh_cancel = Event()
        self._refresh_paused = False
        self._close_after_refresh = False
        self._hub_wait_started: float | None = None
        self.finished.connect(self._completed, Qt.ConnectionType.QueuedConnection)
        self.progress_text.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        self.login_button.clicked.connect(self._login)
        self.logout_button.clicked.connect(self._logout)
        self.password.returnPressed.connect(self.login_button.click)
        self.username.returnPressed.connect(self.password.setFocus)
        self.refresh_button.clicked.connect(lambda: self._refresh(manual=True))
        self.stop_refresh_button.clicked.connect(self._stop_refresh)
        self.open_environment_id.triggered.connect(lambda: self._choose_environment_id("open"))
        self.close_environment_id.triggered.connect(lambda: self._choose_environment_id("close"))
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(350)
        self.search_timer.timeout.connect(self._refresh)
        self.search.textChanged.connect(self._environment_search_changed)
        self.search.returnPressed.connect(self._submit_environment_search)
        self.environment_query_field.currentIndexChanged.connect(self._environment_search_changed)
        self.group_filter.changed.connect(self._environment_search_changed)
        self.environment_prev.clicked.connect(lambda: self._move_environment_page(-1))
        self.environment_next.clicked.connect(lambda: self._move_environment_page(1))
        self.status_filter.changed.connect(self._render)
        self.table.action_requested.connect(self._act)
        self.table.task_requested.connect(self._use_for_ads)
        self.check_button.clicked.connect(lambda: self._check(manual=True))
        self.check_button.setEnabled(bool(self.profile.token_ref))
        self.check_timer = QTimer(self)
        self.check_timer.setSingleShot(True)
        self.check_timer.timeout.connect(self._check)
        self.pulse = QTimer(self)
        self.pulse.timeout.connect(self._report)
        self.polling = QTimer(self)
        self.polling.timeout.connect(self._poll)
        self.resources = QTimer(self)
        self.resources.timeout.connect(self._measure)
        self.task_timer = QTimer(self)
        self.task_timer.setSingleShot(True)
        self.task_timer.timeout.connect(self._task_report)
        self.task_event.connect(self._task_progress, Qt.ConnectionType.QueuedConnection)
        self.pages.currentChanged.connect(self._page_changed)
        self._render()

    def start(self):
        journal.recover(self.data_dir)
        self.limit = journal.get_limit(self.data_dir)
        self._request_environment_groups()
        self._refresh()
        self._report()
        self._check()
        self.pulse.start(15_000)
        self.polling.start(5_000)
        self.resources.start(2_000)

    def shutdown(self):
        self._stopping = True
        self._refresh_cancel.set()
        self._picker_cancel.set()
        self._pending_auth = None
        self.password.setText("")
        if self.dispatcher:
            self.dispatcher.cancel.set()
        if self.ads:
            self.ads.shutdown()
        for timer in [
            self.polling,
            self.check_timer,
            self.pulse,
            self.task_timer,
            self.resources,
            self.search_timer,
        ]:
            timer.stop()
        self.workers.shutdown(wait=True, cancel_futures=True)

    def _submit(self, name, function):
        if self._stopping or name in self._active:
            return
        if name in {"ads-run", "ads-editor", "workflow"} and "refresh" in self._active:
            self._refresh_cancel.set()
        if name in {"open", "close", "ads-run", "ads-editor", "workflow"}:
            self._picker_request = None
            self._picker_cancel.set()
        self._active.add(name)

        def execute():
            result, message = None, ""
            try:
                result = function()
            except ClientError as exc:
                message = str(exc)
            except (sqlite3.Error, OSError):
                message = "本机读写失败，请检查磁盘空间与目录权限。"
            except Exception:
                # Never propagate raw API data, tokens or process command lines.
                message = "操作失败，请检查本机配置和服务版本。"
            self.finished.emit(name, result, message)

        self.workers.submit(execute)

    @property
    def _changing_account(self):
        return self._pending_auth is not None or bool(self._active & {"login", "logout"})

    def _login(self):
        if (
            self._changing_account
            or self._id_action
            or self._active & {"update", "workflow", "ads-run", "ads-editor"}
        ):
            return
        address, alias = self.server.text().strip(), self.alias.text().strip()
        username, password = self.username.text().strip(), self.password.text()
        self.password.setText("")
        if not all((address, alias, username, password)):
            self.auth_note.setText("请填写总控地址、设备别名、账号和密码。")
            return
        if self.profile.token_ref and self.profile.member != username:
            self.auth_note.setText("切换账号前，请先退出登录。")
            return
        self._queue_auth(
            "login", lambda: reporting.login(self.data_dir, address, alias, username, password)
        )

    def _logout(self):
        if (
            self._changing_account
            or not self.profile.token_ref
            or self._id_action
            or self._active & {"update", "workflow", "ads-run", "ads-editor"}
        ):
            return
        choice = QMessageBox.question(
            self,
            "退出登录",
            "退出后将停止上报和检查更新，Hubstudio 仍可使用。\n退出后可以登录其他账号。确认退出吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice == QMessageBox.StandardButton.Yes:
            self._queue_auth("logout", lambda: reporting.logout(self.data_dir))

    def _queue_auth(self, action, operation):
        # Let in-flight heartbeats and queued event uploads finish under the
        # original credential. Suppress new requests until the transition ends.
        self._pending_auth = (action, operation)
        self.password.setText("")
        self.check_button.setEnabled(False)
        self.set_account_enabled(False)
        self.auth_note.setText("正在等待本次上报完成…")
        self._sync_workflow()
        self._run_pending_auth()

    def _run_pending_auth(self):
        if self._pending_auth and not self._active.intersection(
            {
                "pulse",
                "flush",
                "update",
                "tasks",
                "ads-sync",
                "ads-data",
                "ads-load",
                "ads-plugin-update",
            }
        ):
            action, operation = self._pending_auth
            self._pending_auth = None
            self.auth_note.setText("正在登录…" if action == "login" else "正在退出登录…")
            self._submit(action, operation)

    def _auth_finished(self, name, result, error):
        self.set_account_enabled(True)
        if error:
            self.auth_note.setText(error)
            self.check_button.setEnabled(bool(self.profile.token_ref))
            self.password.setFocus()
            return
        self.check_timer.stop()
        self._retry = 15
        self._offline = False
        self._task_retry = 0.0
        self.profile = result
        self.show_account(result)
        if self.ads:
            self.ads.change_profile()
        self.auth_note.setText("已退出，可登录其他账号。" if name == "logout" else "")
        self.check_button.setEnabled(bool(result.token_ref))
        self.check_button.setText("检查更新")
        self.last_check.setText("尚未检查")
        self.progress.hide()
        self.progress.reset()
        if result.token_ref:
            self._report()
            self._check()
        else:
            self.update_note.setText("请先在连接设置中登录总控账号。")
            self.username.setFocus()

    def _report(self):
        profile = self.profile
        if not profile.token_ref or self._changing_account:
            return
        self._task_report()
        self._flush()

    def _runtime(self):
        if self.ads and "ads-run" in self._active:
            sample = self.monitor.read()
            running, queued, blocked = self.ads.usage
            return Runtime(
                cpu_percent=sample.cpu,
                available_mb=sample.available_mb,
                max_concurrency=self.limit,
                running=running,
                queued=queued,
                blocked_reason=blocked,
            )
        dispatcher = self.dispatcher
        if dispatcher:
            return dispatcher.runtime()
        sample = self.monitor.read()
        return Runtime(
            cpu_percent=sample.cpu,
            available_mb=sample.available_mb,
            max_concurrency=self.limit,
            running=0,
            queued=0,
        )

    def _measure(self):
        if self.current_page == Page.ENVIRONMENTS and self._hub_wait_started is not None:
            elapsed = int(time.monotonic() - self._hub_wait_started)
            self.last_refresh.setText(f"已等待 {elapsed} 秒")
        if self.current_page in (Page.PREVIEW_BATCH, Page.ADS):
            profile = self.profile
            self._submit(
                "measure",
                lambda: (
                    self._runtime(),
                    journal.pending(self.data_dir, profile),
                    profile,
                    journal.conflicts(self.data_dir, profile),
                ),
            )

    def _task_report(self):
        value = self.profile
        if self._changing_account or not value.token_ref:
            return
        self._submit(
            "pulse",
            lambda: reporting.heartbeat(
                value, updater.revision(self.data_dir), self._runtime(), self.data_dir
            ),
        )
        self._send_events()

    def _send_events(self):
        value = self.profile
        if not self._changing_account and value.token_ref and time.monotonic() >= self._task_retry:
            self._submit("tasks", lambda: journal.flush(self.data_dir, value))

    @Slot(object)
    def _task_progress(self, event):
        if self._stopping:
            return
        if self.batch and not self._single:
            self.batch.event(event)
        if self._single and event.step in ("open", "finish"):
            self.workflow.cancel.hide()
        if self.profile.token_ref and not self.task_timer.isActive():
            self.task_timer.start(500)

    def _flush(self):
        value = self.profile
        if not value.token_ref or self._changing_account:
            return
        self._submit(
            "flush",
            lambda: updater.flush(
                self.data_dir, value.server_url, value.device_id, reporting.credentials(value)
            ),
        )

    def _check(self, *, manual=False):
        value = self.profile
        if not value.token_ref or "update" in self._active:
            return
        if (
            self._changing_account
            or self._id_action
            or self._active & {"workflow", "ads-run", "ads-editor", "ads-plugin-update"}
        ):
            self.check_timer.start(15_000)
            return
        self.check_timer.stop()
        self.check_button.setEnabled(False)
        # A check may hand over to the independent updater and exit the app.
        for control in (self.login_button, self.logout_button):
            control.setEnabled(False)
            control.setToolTip("正在检查或下载更新，请稍后操作。")
        self._progress("正在检查更新…")
        self._submit(
            "update",
            lambda: updater.check(
                self.data_dir,
                value.server_url,
                value.server_url,
                value.device_id,
                reporting.credentials(value),
                self.progress_text.emit,
                manual=manual,
            ),
        )

        self._sync_workflow()

    @Slot(str)
    def _progress(self, message: str):
        self.update_note.setText(message)
        if percentage := re.search(r"(\d+)%$", message):
            self.progress.setRange(0, 100)
            self.progress.setValue(min(100, int(percentage.group(1))))
        else:
            self.progress.setRange(0, 0)
        self.progress.show()

    def _checked(self, result, error):
        self.progress.hide()
        self.check_button.setEnabled(True)
        if result == "EXIT":
            self._stopping = True
            self._refresh_cancel.set()
            QApplication.quit()
            return
        for control in (self.login_button, self.logout_button):
            control.setEnabled(True)
            control.setToolTip("")
        self._flush()
        if error:
            self.update_note.setText(error)
        if result == "OK":
            delay = 6 * 3600 + random.randint(-300, 300)
            self._retry = 15
            self.source_status.setText("已连接")
            self.check_button.setText("检查更新")
        elif result == "WAIT":
            delay = 15
            self.source_status.setText("等待中")
            self.check_button.setText("再次检查")
        else:
            delay = self._retry
            self._retry = min(300, self._retry * 2)
            self.source_status.setText("检查失败")
            self.check_button.setText("重试更新")
        self.last_check.setText("上次检查    " + datetime.now().strftime("%m-%d %H:%M:%S"))
        self.check_timer.start(delay * 1000)

    def _sync_workflow(self):
        self.environment_id_button.setEnabled(self._can_operate_by_id())
        locked = bool(
            self._active
            & {"open", "close", "workflow", "update", "sheet", "template", "ads-run", "ads-editor"}
            or self._pending_action
            or self._id_action
            or self._changing_account
        )
        hub_lock_note = ""
        if "ads-editor" in self._active:
            hub_lock_note = "管理员调试正在运行。到「Google Ads」结束调试后可启停环境。"
        elif "ads-run" in self._active:
            hub_lock_note = "Google Ads 任务正在运行。到「Google Ads」查看进度或暂停。"
        self.hub_lock_note.setText(hub_lock_note)
        self.hub_lock_note.setVisible(bool(hub_lock_note))
        if self.workflow:
            self.workflow.sync(
                self._rows,
                (self._hub_ready and not self._last_hub_error)
                or self.workflow.environment.current_row() is not None,
                locked,
                "refresh" in self._active or self._manual_pending,
                self._last_hub_error,
            )
        if self.batch:
            self.batch.sync(
                locked,
                "workflow" in self._active and not self._single,
                self._manual_pending or "refresh" in self._active,
            )
        if self.ads:
            ready = (
                self._hub_ready and not self._last_hub_error
            ) or self.ads.env.current_row() is not None
            self.ads.sync(self._rows, ready, locked)

    def _use_for_ads(self, row: Row):
        if row not in self._rows or row.action != "打开" or not self._hub_ready:
            self.hub_note.setText("环境状态已变化，请刷新后重选。")
            return
        self.show_page(Page.ADS)
        self.ads.env.select_row(row)
        self.ads.choose_environment(row.code)

    def _load_history(self):
        try:
            self.workflow.show_history(workflows.history(self.data_dir))
        except (OSError, sqlite3.Error):
            self.workflow.empty.setText("暂时无法读取本地历史。")
            self.workflow.empty.show()

    @Slot()
    def _run_workflow(self):
        view = self.workflow
        if (
            self._stopping
            or not view
            or self._changing_account
            or (not self._hub_ready and view.environment.current_row() is None)
            or self._pending_action
            or self._manual_pending
            or self._active & {"workflow", "open", "close", "refresh", "update", "ads-run", "ads-editor"}
        ):
            return
        request = view.request()
        try:
            request.validate()
            row = view.environment.current_row()
            if not row or row.code != request.code or row.action != "打开":
                raise ClientError("环境已不可用，请刷新后重选。")
        except ClientError as exc:
            view.error(str(exc))
            return
        view.started(request)
        self._dispatch([sheets.Job(1, request)], single=True)

    def _dispatch(self, jobs, *, single):
        self._single = single
        self.dispatcher = Dispatcher(self.hub, self.profile, self.limit, self.monitor)
        dispatcher = self.dispatcher
        self.set_account_enabled(False)
        self.check_button.setEnabled(False)
        self.refresh_button.setEnabled(False)

        def run():
            report = self.workflow_progress.emit if single else lambda _: None
            return dispatcher.run(jobs, notify=self.task_event.emit, progress=report)

        self._submit("workflow", run)
        self._render()

    def _workflow_finished(self, result, error):
        self.dispatcher = None
        self.set_account_enabled(True)
        self.check_button.setEnabled(bool(self.profile.token_ref))
        if self._single:
            if error:
                self.workflow.error(error)
            else:
                self.workflow.finished(result[0])
        if self.workflow:
            self._load_history()
        if self.batch:
            self.batch.refresh_history()
            if error:
                self.batch.note.setText(error)
        self._measure()
        if self.profile.token_ref:
            self.task_timer.start(100)
        self._hub_ready = False
        self._render()
        self._refresh()

    def _choose_sheet(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入任务", "", "任务表格 (*.xlsx *.csv)")
        if filename:
            self.batch.preview([])
            self.batch.note.setText("正在校验任务表格…")
            self._submit("sheet", lambda: sheets.load(Path(filename)))
            self._sync_workflow()

    def _template(self):
        filename, selected = QFileDialog.getSaveFileName(
            self, "保存模板", "AutoMagic-任务模板.xlsx", "Excel (*.xlsx);;CSV (*.csv)"
        )
        if filename:
            path = Path(filename)
            if not path.suffix:
                path = path.with_suffix(".csv" if selected.startswith("CSV") else ".xlsx")
            self._submit("template", lambda: sheets.template(path))
            self._sync_workflow()

    def _set_limit(self, value):
        try:
            journal.set_limit(self.data_dir, value)
            self.limit = value
        except (sqlite3.Error, OSError, ClientError):
            note = self.ads.notice if self.current_page == Page.ADS else self.batch.note
            note.setText("并发上限未保存，请检查本机数据库。")
        for view in (self.batch, self.ads.stats if self.ads else None):
            if view and view.limit.value() != self.limit:
                with QSignalBlocker(view.limit):
                    view.limit.setValue(self.limit)

    def _run_batch(self):
        if (
            self._stopping
            or not self.batch.start.isEnabled()
            or self.dispatcher
            or self._changing_account
        ):
            return
        if not self._hub_ready:
            self.batch.note.setText(self._last_hub_error or "正在读取环境，稍后请再试。")
            self._refresh()
            return
        jobs = self.batch.jobs
        self.batch.started()
        self._dispatch(jobs, single=False)

    def _stop_batch(self):
        if self.dispatcher:
            self.dispatcher.cancel.set()
            if self._single:
                self.workflow.cancel.setEnabled(False)
                self.workflow.details.setText("已请求取消。若环境已开始启动，将等待执行和回收。")
            else:
                self.batch.stop.setEnabled(False)
                self.batch.note.setText("已停止启动新任务。正在等待已打开的环境执行和回收。")

    def closeEvent(self, event):
        if self._active & {"ads-run", "ads-editor"}:
            event.ignore()
            self.show_page(Page.ADS)
            if "ads-editor" in self._active:
                self.ads._editor_feedback("调试会话仍在运行。结束调试后可关闭客户端。")
            else:
                self.ads.notice.setText("Google Ads 任务仍在运行，请等待当前操作结束后再关闭。")
            return
        if "workflow" in self._active:
            event.ignore()
            self.show_page(Page.PREVIEW if self._single else Page.PREVIEW_BATCH)
            notice = self.workflow.details if self._single else self.batch.note
            notice.setText("工作流仍在运行，请等待环境回收后再关闭客户端。")
            return
        if self._active & {"open", "close"}:
            event.ignore()
            self.show_page(Page.ENVIRONMENTS)
            self.hub_note.setText("正在等待 HubStudio 确认环境操作，完成后可关闭客户端。")
            return
        if "refresh" in self._active:
            event.ignore()
            self._close_after_refresh = True
            self._pending_action = None
            self._id_action = None
            self._manual_pending = False
            self._refresh_cancel.set()
            self.show_page(Page.ENVIRONMENTS)
            self.stop_refresh_button.setEnabled(False)
            self.hub_note.setText("正在结束当前列表请求，随后关闭客户端…")
            return
        super().closeEvent(event)

    def _page_changed(self):
        section = self.current_page
        if section != Page.SETTINGS:
            self.password.setText("")
        if section == Page.PREVIEW and not self.workflow:
            self.workflow = WorkflowView(self.workflow_body)
            self._connect_environment_picker(self.workflow.environment)
            self.workflow.run.clicked.connect(self._run_workflow)
            self.workflow.cancel.clicked.connect(self._stop_batch)
            self.workflow.refresh.clicked.connect(lambda: self._refresh(manual=True))
            self.workflow.recent.cellDoubleClicked.connect(
                lambda row, _: show_timeline(
                    self, self.data_dir, self.workflow.recent.item(row, 3).toolTip()
                )
            )
            self.workflow_progress.connect(
                self.workflow.status.setText, Qt.ConnectionType.QueuedConnection
            )
            self._load_history()
            self._sync_workflow()
        if section == Page.PREVIEW_BATCH:
            if not self.batch:
                self.batch = BatchView(self.batch_body, self.data_dir, self.limit)
                self.batch.load.clicked.connect(self._choose_sheet)
                self.batch.template.clicked.connect(self._template)
                self.batch.start.clicked.connect(self._run_batch)
                self.batch.stop.clicked.connect(self._stop_batch)
                self.batch.limit.valueChanged.connect(self._set_limit)
            self._sync_workflow()
            self._measure()
        if section == Page.ADS:
            if not self.ads:
                self.ads = AdsView(self, self.ads_body)
                self._connect_environment_picker(self.ads.env)
                self.ads.stats.limit.valueChanged.connect(self._set_limit)
                self.ads.change_profile()
            else:
                self.ads.reload()
            self._sync_workflow()
            self._measure()
        if section in (Page.ENVIRONMENTS, Page.PREVIEW) or (
            section in (Page.PREVIEW_BATCH, Page.ADS) and not self._hub_ready
        ):
            self._refresh()

    def _poll(self):
        if (
            self.current_page in (Page.ENVIRONMENTS, Page.PREVIEW, Page.PREVIEW_BATCH, Page.ADS)
            and not (self.current_page == Page.ADS and self._hub_ready)
            and self.isVisible()
            and not self.isMinimized()
        ) or any(row.state == "已打开" for row in self._rows):
            self._refresh()
        if (
            not (self._refresh_paused or self._id_action or self._pending_action)
            and not self._active & {"open", "close", "workflow", "ads-run", "ads-editor", "update"}
            and time.monotonic() >= self._next_hold_check
        ):
            self._next_hold_check = time.monotonic() + 20
            visible = {row.code for row in self._rows}
            self._submit("environment-holds", lambda: self.hub.reconcile_offpage_holds(visible))

    def _request_environment_groups(self):
        self._submit("environment-groups", self.hub.api.list_groups)

    def _environment_query(self):
        return (
            self._environment_page_number,
            self.environment_query_field.currentData() or "name",
            self.search.text().strip(),
            self.group_filter.value,
        )

    def _environment_search_changed(self, *_):
        self._environment_page_number = 1
        self._queue_environment_page(delay=True)

    def _submit_environment_search(self):
        self._environment_page_number = 1
        self._queue_environment_page()

    def _move_environment_page(self, offset):
        page = self._environment_page
        if not page:
            return
        last = max(1, (page.total + page.size - 1) // page.size)
        target = max(1, min(last, page.page + offset))
        if target != page.page:
            self._environment_page_number = target
            self._queue_environment_page()

    def _queue_environment_page(self, *, delay=False):
        if self._stopping or self._close_after_refresh:
            return
        self._query_pending = True
        self._refresh_paused = False
        if not self._pending_action:
            self._hub_ready = False
        if "refresh" in self._active:
            self._refresh_cancel.set()
            if not (self._id_action or self._pending_action):
                self.hub_note.setText("正在切换查询条件，等待当前请求结束…")
        else:
            self.hub_note.setText("等待查询 HubStudio 环境…")
        self._render()
        if delay:
            self.search_timer.start()
        else:
            self.search_timer.stop()
            self._refresh()

    @staticmethod
    def _picker_field(text):
        if _ENVIRONMENT_ID.fullmatch(text):
            return "id", text
        if text.startswith("#") and _ENVIRONMENT_ID.fullmatch(text[1:]):
            return "serial", text[1:]
        if text:
            try:
                ip_address(text)
            except ValueError:
                pass
            else:
                return "ip", text
        return "name", text

    def _connect_environment_picker(self, picker):
        picker.set_remote()
        picker.remote_requested.connect(lambda text, page: self._request_picker_page(picker, text, page))

    def _request_picker_page(self, picker, text, page):
        if self._stopping or self._close_after_refresh:
            return
        if (
            self._id_action
            or self._pending_action
            or self._active & {"open", "close", "workflow", "ads-run"}
        ):
            picker.set_remote_results(text, page, [], 0, "环境操作正在进行，请稍后查询。")
            return
        self._picker_generation += 1
        self._picker_request = (self._picker_generation, picker, text, page)
        if "environment-picker" in self._active:
            self._picker_cancel.set()
        else:
            self._load_picker_page()

    def _load_picker_page(self):
        if self._picker_request is None:
            return
        self._picker_started = self._picker_request
        _, _, text, page = self._picker_started
        field, query = self._picker_field(text)
        self._picker_cancel.clear()
        self._submit(
            "environment-picker",
            lambda: self.hub.environment_page(
                page, field=field, query=query, cancel=self._picker_cancel.is_set, reconcile=False
            ),
        )

    def _picker_finished(self, result, error):
        if self._picker_request == self._picker_started:
            _, picker, text, page = self._picker_started
            self._picker_request = None
            picker.set_remote_results(
                text, page, result.rows if result else [], result.total if result else 0, error
            )
        else:
            self._load_picker_page()

    def _refresh(self, manual=False, *, status_only=False):
        if (
            self._stopping
            or self._close_after_refresh
            or self._id_action
            or self._active & {"open", "close", "workflow", "ads-run"}
        ):
            return
        if self._refresh_paused and not (manual or status_only):
            # A finished task unlocks manual refresh even when polling stays paused.
            if "refresh" not in self._active:
                self.refresh_button.setEnabled(True)
            return
        if self.search_timer.isActive():
            if not manual:
                return
            self.search_timer.stop()
        if "refresh" in self._active:
            if manual and not self._pending_action and not self._refreshing_list:
                self._manual_pending = True
                self.refresh_button.setEnabled(False)
            return
        key = self._environment_query()
        previous = self._environment_page
        reload = (
            previous is None
            or key != self._loaded_query
            or self._query_pending
            or (not status_only and (manual or time.monotonic() >= self._next_list_load))
        )
        if manual:
            self._refresh_paused = False
            self._request_environment_groups()
        self._query_pending = False
        self._refresh_cancel.clear()
        self._refreshing_list = reload
        self._manual_refresh = manual
        if reload or not self._hub_ready:
            self.refresh_button.setEnabled(False)
        if reload:
            self._hub_wait_started = time.monotonic()
            self.hub_note.setText(f"正在读取 HubStudio 环境第 {key[0]} 页…")
        self.stop_refresh_button.setEnabled(True)
        self.stop_refresh_button.show()
        reconcile = "ads-editor" not in self._active

        def fetch():
            try:
                if reload:
                    page, field, query, group = key
                    payload = self.hub.environment_page(
                        page,
                        field=field,
                        query=query,
                        group=group,
                        manual=manual,
                        cancel=self._refresh_cancel.is_set,
                        reconcile=reconcile,
                    )
                else:
                    payload = self.hub.refresh_environment_page(
                        previous,
                        cancel=self._refresh_cancel.is_set,
                        reconcile=reconcile,
                    )
                return payload, reload, key
            except RefreshCancelled:
                return None
            except ClientError:
                if self._refresh_cancel.is_set():
                    return None
                raise

        self._submit("refresh", fetch)
        self._render()

    def _stop_refresh(self):
        if "refresh" in self._active and not self._pending_action and not self._id_action:
            self._manual_pending = False
            self._query_pending = False
            self.search_timer.stop()
            self._refresh_paused = True
            self._refresh_cancel.set()
            self.stop_refresh_button.setEnabled(False)
            self.hub_note.setText("已请求停止，等待当前 HubStudio 请求返回…")

    def _can_operate_by_id(self):
        return not (
            self._stopping
            or self._close_after_refresh
            or self._changing_account
            or self._pending_action
            or self._id_action
            or self._active & {"open", "close", "workflow", "ads-run", "ads-editor", "update"}
        )

    def _choose_environment_id(self, action):
        if not self._can_operate_by_id():
            return
        title = "按 ID 打开环境" if action == "open" else "按 ID 关闭环境"
        prompt = "HubStudio 环境 ID" if action == "open" else "本客户端打开的 HubStudio 环境 ID"
        search = self.search.text().strip()
        value, accepted = QInputDialog.getText(
            self, title, prompt, text=search if _ENVIRONMENT_ID.fullmatch(search) else ""
        )
        if not accepted or not self._can_operate_by_id():
            return
        code = value.strip()
        if not _ENVIRONMENT_ID.fullmatch(code):
            self.hub_note.setText("请输入有效的 HubStudio 环境 ID。")
            return
        self._id_action = action, code
        self._manual_pending = False
        self._hub_wait_started = time.monotonic()
        self.refresh_button.setEnabled(False)
        self.set_account_enabled(False)
        self.check_button.setEnabled(False)
        if "refresh" in self._active:
            self._refresh_cancel.set()
            self.stop_refresh_button.setEnabled(False)
            self.hub_note.setText("正在结束当前列表请求，随后复核指定环境…")
            self._render()
        else:
            self._operate_by_id()

    def _operate_by_id(self):
        action, code = self._id_action
        self._hub_wait_started = time.monotonic()
        if action == "open":
            self.hub_note.setText(f"正在复核环境 {code} 并打开…")
            self._submit("open", lambda: self.hub.open(code, expected_team=""))
        else:
            self.hub_note.setText(f"正在复核环境 {code} 并关闭…")
            self._submit("close", lambda: self.hub.close(code))
        self._render()

    def _act(self, row: Row):
        if (
            not self._hub_ready
            or row not in self._rows
            or not row.action
            or self._active & {"open", "close", "workflow", "ads-run", "ads-editor"}
            or self._pending_action
            or self._id_action
            or self._manual_pending
        ):
            return
        self.refresh_button.setEnabled(False)
        self._hub_wait_started = time.monotonic()
        if "refresh" in self._active:
            # Interrupt a broad refresh. The operation will revalidate this exact target.
            self._pending_action = row
            self._refresh_cancel.set()
            self.stop_refresh_button.setEnabled(False)
            self.hub_note.setText("正在结束当前列表请求，随后复核所选环境…")
        elif row.action == "打开":
            self.hub_note.setText(f"正在打开环境 {row.code}…")
            self._submit("open", lambda: self.hub.open(row.code, expected_team=row.team))
        elif row.action == "关闭":
            self.hub_note.setText(f"正在关闭环境 {row.code}…")
            self._submit("close", lambda: self.hub.close(row.code))
        self._render()

    def _render(self):
        if self._last_hub_error:
            title = "暂时无法连接 Hubstudio"
            detail = self._last_hub_error
        elif not self._hub_ready:
            title = "已停止刷新" if self._refresh_paused else "正在读取 HubStudio 环境…"
            detail = (
                "点击「刷新列表」继续。" if self._refresh_paused else "正在等待本机 HubStudio 响应。"
            )
        else:
            filtered = bool(self.search.text().strip() or self.group_filter.value is not None)
            title = "没有匹配的环境" if filtered else "暂无可用环境"
            detail = (
                "请核对搜索字段和查询条件。"
                if filtered
                else "请在 Hubstudio 中确认当前账号有可用的浏览器环境。"
            )
        busy = not self._hub_ready or bool(
            self._pending_action
            or self._id_action
            or self._active & {"open", "close", "workflow", "ads-run", "ads-editor"}
        )
        shown = self._rows
        self.loading.setVisible(
            not shown and "refresh" in self._active and not self._refresh_cancel.is_set()
        )
        page = self._environment_page
        self.display_rows(
            shown,
            title,
            detail,
            busy,
            total=page.total if page else 0,
            current=page.page if page else 1,
            pager_enabled=self._hub_ready and not self._query_pending,
        )
        self._sync_workflow()

    def _hub_finished(self, name, result, error):
        if name in ("open", "close"):
            self.hub_note.setText(error or result)
            if self._id_action is not None:
                self._id_action = None
                self.set_account_enabled(True)
                self.check_button.setEnabled(bool(self.profile.token_ref))
                if not self._hub_ready:
                    self._refresh_paused = True
                    self._hub_wait_started = None
                    self.last_refresh.setText("环境列表未完成")
                    self.refresh_button.setEnabled(True)
                    if not error:
                        self._last_hub_error = ""
                        self.hub_status.setText("已连接")
                        self.refresh_button.setText("  刷新列表")
                    self._render()
                    return
            self._hub_ready = False
            self._refresh(status_only=True)
            return
        self.stop_refresh_button.hide()
        self.refresh_button.setEnabled(True)
        self._hub_wait_started = None
        if self._close_after_refresh:
            self._close_after_refresh = False
            QTimer.singleShot(0, self.close)
            return
        if self._id_action is not None:
            self._operate_by_id()
            return
        pending, self._pending_action = self._pending_action, None
        if result is not None and result[2] != self._environment_query():
            result = None
        if not pending and self._query_pending and result is None:
            self._render()
            if not self.search_timer.isActive():
                self._refresh()
            return
        changed_page = False
        if error:
            if self._rows:
                soon = time.monotonic() + 30
                self._next_list_load = soon if self._refreshing_list else min(self._next_list_load, soon)
            self._hub_ready = False
            self._last_hub_error = error
            self.hub_status.setText("未连接")
            self.refresh_button.setText("  重新连接")
            self.hub_note.setText(error if self._rows else "")
            self.last_refresh.setText(
                "显示已读取的环境，已暂停操作。正在自动重试…" if self._rows else "正在自动重试…"
            )
        elif result is not None:
            page, reloaded, query = result
            last = max(1, (page.total + page.size - 1) // page.size)
            if page.page > last:
                self._environment_page_number = last
                self._queue_environment_page()
                return
            changed_page = query != self._loaded_query
            if reloaded:
                self._next_list_load = time.monotonic() + 300
            if self._last_hub_error or self._manual_refresh or reloaded:
                self.hub_note.clear()
            self._last_hub_error = ""
            self.hub_status.setText("已连接")
            self.refresh_button.setText("  刷新列表")
            self.last_refresh.setText("状态更新于    " + datetime.now().strftime("%H:%M:%S"))
            self._hub_ready = True
            self._environment_page = page
            self._loaded_query = query
            self._rows = page.rows
        else:
            self.hub_note.setText("已停止刷新。")
            self.last_refresh.setText("已停止刷新")
        if pending and not error:
            current = next(
                (
                    r
                    for r in self._rows
                    if r.code == pending.code and r.action == pending.action and r.team == pending.team
                ),
                None,
            )
            if current is not None:
                self._act(current)
                return
            self.hub_note.setText("环境状态已变化，请核对后再操作。")
        self._render()
        if changed_page:
            self.table.scrollToTop()
        if self._query_pending and not self.search_timer.isActive():
            self._refresh()
        elif self._manual_pending:
            self._manual_pending = False
            self._refresh(manual=True)

    @Slot(str, object, str)
    def _completed(self, name, result, error):
        self._active.discard(name)
        if self._stopping:
            return
        if name == "workflow":
            self._workflow_finished(result, error)
        elif name.startswith("ads-"):
            self.ads.completed(name, result, error)
            self._sync_workflow()
            self._run_pending_auth()
        elif name in ("sheet", "template"):
            if error:
                self.batch.note.setText(error)
            elif name == "sheet":
                self.batch.preview(result)
            else:
                self.batch.note.setText("模板已保存。填写后导入，先核对参数再开始执行。")
            self._sync_workflow()
        elif name == "measure":
            if not error and result[2] == self.profile:
                for view in (self.batch, self.ads.stats if self.ads else None):
                    if view:
                        view.show_resources(
                            result[0], result[1], bool(self.profile.token_ref), result[3]
                        )
        elif name in ("login", "logout"):
            self._auth_finished(name, result, error)
            self._sync_workflow()
        elif self._pending_auth and name in ("pulse", "flush", "update", "tasks"):
            if name == "update" and result == "EXIT":
                self._stopping = True
                self._refresh_cancel.set()
                QApplication.quit()
                return
            self._run_pending_auth()
        elif name == "tasks":
            if error:
                self._task_retry = time.monotonic() + 10
            elif result:
                self._send_events()
                self._measure()
        elif name == "pulse":
            self.report_status.setText("未连接" if error else "已连接")
            self.heartbeat_note.setText(error or f"上次心跳    {result:%H:%M:%S}")
            if not error and self.ads and self.current_page == Page.ADS:
                self.ads.reload()
            if self._offline and not error:
                self._check()
            self._offline = bool(error)
        elif name == "update":
            self._checked(result, error)
        elif name == "environment-picker":
            self._picker_finished(result, error)
        elif name == "environment-groups":
            if not error:
                previous = self.group_filter.value
                self.group_filter.set_options(result)
                if previous != self.group_filter.value:
                    self._environment_search_changed()
                else:
                    self._sync_workflow()
        elif name not in {"flush", "environment-holds"}:
            self._hub_finished(name, result, error)
        if name == "update":
            self._sync_workflow()
