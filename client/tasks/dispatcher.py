"""One batch, one independently tracked task per row. Never retry an execution."""

import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Event, Lock

from contracts.tasks import MAX_CONCURRENCY, Runtime, TaskEvent

from .. import executor, workflows
from ..hubstudio import Environments
from ..storage import ClientError, Profile
from . import journal
from .resources import Monitor
from .sheets import MAX_JOBS, Job

WAIT_SECONDS = 300


class Dispatcher:
    def __init__(self, hub: Environments, profile: Profile, limit: int, monitor: Monitor):
        if type(limit) is not int or not 1 <= limit <= MAX_CONCURRENCY:
            raise ClientError("并发上限超出范围。")
        self.hub = hub
        self.profile = profile
        self.limit = limit
        self.monitor = monitor
        self.cancel = Event()
        self._lock = Lock()
        self._running = self._queued = 0
        self._waiting = {}
        self._opened: set[str] = set()
        self._blocked = None

    def runtime(self) -> Runtime:
        sample = self.monitor.read()
        with self._lock:
            return Runtime(
                cpu_percent=sample.cpu,
                available_mb=sample.available_mb,
                max_concurrency=self.limit,
                running=self._running,
                queued=self._queued,
                blocked_reason=self._blocked or next(iter(self._waiting.values()), None),
            )

    def _execute(self, request, initial, notify, progress):
        since = None

        def check():
            nonlocal since
            if self.cancel.is_set():
                raise workflows.LaunchStopped(True)
            # Hubstudio serializes actual launches. Recheck under its control lock
            # because the grant lookup and any previous launch may take minutes.
            capacity, reason = self.monitor.read(fresh=True).capacity(self.limit)
            with self._lock:
                if capacity and len(self._opened) >= capacity:
                    reason = "memory"
                if reason:
                    self._waiting[request.run_id] = reason
                else:
                    self._waiting.pop(request.run_id, None)
            if reason:
                if since is None:
                    since = time.monotonic()
                if time.monotonic() - since >= WAIT_SECONDS:
                    raise workflows.LaunchStopped(False)
            if self.cancel.is_set():
                raise workflows.LaunchStopped(True)
            return not reason

        def step(event):
            if event.step == "open":
                # This callback runs inside Hubstudio's serialized launch section.
                # Count a starting browser before it appears in system readings.
                with self._lock:
                    self._opened.add(request.run_id)
            notify(event)

        result = None
        try:
            result = executor.run_one(
                self.hub,
                request,
                initial,
                notify=step,
                progress=progress,
                allow_open=check,
            )
            return result
        finally:
            with self._lock:
                self._waiting.pop(request.run_id, None)
                if result and not result.cleanup:
                    self._opened.discard(request.run_id)

    def run(
        self, jobs: list[Job], *, notify=lambda _: None, progress=lambda _: None
    ) -> list[workflows.Result]:
        if not 1 <= len(jobs) <= MAX_JOBS:
            raise ClientError(f"每批应有 1 至 {MAX_JOBS} 项任务。")
        events = journal.enqueue(self.hub.data_dir, jobs, self.profile)
        pending = list(range(len(jobs)))
        results = {}
        active = {}
        unresolved = set()
        since = None
        with self._lock:
            self._queued = len(jobs)
        for event in events:
            notify(event)
        with ThreadPoolExecutor(max_workers=self.limit, thread_name_prefix="execution") as pool:
            while pending or active:
                for future in list(active):
                    if future.done():
                        idx = active.pop(future)
                        result = results[idx] = future.result()
                        if result.cleanup:
                            unresolved.add(result.code)
                in_use = {jobs[i].request.code for i in active.values()}
                capacity, reason = self.monitor.read().capacity(self.limit)
                # Unknown ownership must not let a long queue leak unlimited browsers.
                free = self.limit - len(active) - len(unresolved)
                capacity = max(0, capacity - len(active) - len(unresolved))
                if free > 0 and capacity == 0 and not reason:
                    reason = "memory"
                blocked = reason if pending and free > 0 else None
                if blocked and not active:
                    if since is None:
                        since = time.monotonic()
                else:
                    since = None
                timed_out = since is not None and time.monotonic() - since >= WAIT_SECONDS
                for idx in pending.copy():
                    request = jobs[idx].request
                    if self.cancel.is_set() or timed_out:
                        cancelled = self.cancel.is_set()
                        code = "CANCELLED" if cancelled else "RESOURCE_TIMEOUT"
                    elif request.code in unresolved or len(unresolved) >= self.limit:
                        cancelled, code = False, "CLEANUP"
                    else:
                        if free <= 0:
                            break
                        if request.code in in_use:
                            continue
                        if capacity <= 0:
                            if blocked and events[idx].step == "queue":
                                event = journal.advance(events[idx], "resources", "queued")
                                journal.save(self.hub.data_dir, event)
                                events[idx] = event
                                notify(event)
                                progress("资源不足，等待恢复后再启动…")
                            break
                        active[pool.submit(self._execute, request, events[idx], notify, progress)] = idx
                        pending.remove(idx)
                        in_use.add(request.code)
                        capacity -= 1
                        free -= 1
                        continue
                    results[idx] = self._skip(request, events[idx], code, cancelled, notify)
                    pending.remove(idx)
                with self._lock:
                    self._running = len(active)
                    self._queued = len(pending)
                    self._blocked = blocked if pending else None
                if active:
                    wait(active, timeout=1, return_when=FIRST_COMPLETED)
                elif pending:
                    self.cancel.wait(1)
        return [results[i] for i in range(len(jobs))]

    def _skip(self, request, last: TaskEvent, code, cancelled, notify):
        result = workflows.Result(
            request.run_id,
            request.code,
            request.workflow_id,
            outcome="cancelled" if cancelled else "failed",
            error_code=code,
            failed_step=last.step,
            detail={
                "CANCELLED": "已取消，未打开环境。",
                "RESOURCE_TIMEOUT": "等待资源超时，未打开环境。",
                "CLEANUP": "前序任务的环境尚未确认释放，已阻止启动。",
            }[code],
        )
        event = journal.advance(last, "finish", result.outcome, error_code=code, failed_step=last.step)
        journal.save(self.hub.data_dir, event)
        notify(event)
        return result
