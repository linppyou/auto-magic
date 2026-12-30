"""Exercise dispatch, the Python executor and SQLite without launching a browser."""

from contextlib import contextmanager
from itertools import count
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from client import storage, workflows
from client.hubstudio import Environments
from client.tasks import dispatcher, journal, resources
from client.tasks.resources import Sample
from client.tasks.sheets import Job

READY = Sample(20, 6144, 8192)
BUSY = Sample(90, 6144, 8192)
LOW = Sample(20, 1280, 8192)


def jobs(*codes):
    return [
        Job(i, workflows.Request(code, "registration", f"AM-{1000 + i}", "本机测试"))
        for i, code in enumerate(codes, 2)
    ]


def timeline(root, job):
    events = [event for event, _ in journal.timeline(root, job.request.run_id)]
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert events[0].step == "queue" and events[-1].step == "finish"
    return events


@pytest.fixture
def machine(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    hub = Environments(tmp_path)
    monitor = SimpleNamespace(read=lambda **kwargs: READY)
    state = SimpleNamespace(opened=[], closed=[], sent=[], leaks=set(), monitor=monitor, root=tmp_path)
    state.make = lambda limit: dispatcher.Dispatcher(hub, storage.profile(tmp_path), limit, monitor)

    @contextmanager
    def preview(code, extension, *, before_open, on_open, on_close, expected_team=None):
        for _ in range(5):
            if before_open():
                break
        else:
            pytest.fail("resources never recovered or timed out")
        on_open()
        state.opened.append(code)
        try:
            yield int(code)
        finally:
            on_close()
            state.closed.append(code)
            if code in state.leaks:
                raise storage.ClientError("未确认关闭")

    def dispatch(port, payload, guard, *, on_send, version_name):
        on_send()
        state.sent.append(payload["run_id"])
        return {**payload, "status": "previewed", "fields": payload["inputs"]}

    monkeypatch.setattr(hub, "preview_session", preview)
    monkeypatch.setattr(
        workflows.bundle,
        "active",
        lambda root: SimpleNamespace(
            path=root,
            digest=workflows.bundle.DIGEST,
            version_name=workflows.bundle.RUNTIME_VERSION,
        ),
    )
    monkeypatch.setattr(workflows.transport, "dispatch", dispatch)
    return state


@pytest.mark.parametrize(
    "sample, expected",
    [
        (READY, (3, None)),
        (Sample(84, 1024 + 768, 8192), (1, None)),
        (Sample(85, 4096, 8192), (0, "cpu")),
        (Sample(20, 1024 + 767, 8192), (0, "memory")),
        (Sample(20, 2000 + 767, 20000), (0, "memory")),
        (Sample(20, 2000 + 1536, 20000), (2, None)),
        (Sample(None, 4096, 8192), (0, "unavailable")),
        (Sample(20, None, None), (0, "unavailable")),
    ],
)
def test_capacity_caps_parallelism_and_reserves_system_memory(sample, expected):
    assert sample.capacity(3) == expected


def test_monitor_does_not_reuse_stale_capacity_after_sampling_error(monkeypatch):
    monitor = resources.Monitor()
    monkeypatch.setattr(resources.psutil, "cpu_percent", lambda **kwargs: READY.cpu)
    memory = SimpleNamespace(available=READY.available_mb * 2**20, total=READY.total_mb * 2**20)
    monkeypatch.setattr(resources.psutil, "virtual_memory", lambda: memory)
    assert monitor.read() == READY

    def unavailable():
        raise OSError

    monkeypatch.setattr(resources.psutil, "virtual_memory", unavailable)
    assert monitor.read(fresh=True).capacity(1) == (0, "unavailable")


def test_limit_is_validated_and_persisted(machine):
    for invalid in (0, 33, True, 1.5):
        with pytest.raises(storage.ClientError):
            machine.make(invalid)
        with pytest.raises(storage.ClientError):
            journal.set_limit(machine.root, invalid)
    journal.set_limit(machine.root, 3)
    storage.initialize(machine.root)
    assert journal.get_limit(machine.root) == 3


def test_distinct_environments_overlap_but_same_environment_runs_in_order(machine):
    batch = jobs("101", "101", "202", "303")
    pool = machine.make(2)
    pair = Barrier(2, timeout=5)
    next_started = Event()
    first, second = batch[0].request.run_id, batch[1].request.run_id
    overlap = []

    def note(event):
        if event.step == "execute" and event.run_id in (first, batch[2].request.run_id):
            pair.wait()
            overlap.append(event.run_id)
            if event.run_id != first:
                # Keep a worker active while another slot is refilled.
                assert next_started.wait(5)
        elif event.step == "open" and event.run_id in (second, batch[3].request.run_id):
            next_started.set()

    results = pool.run(batch, notify=note)
    assert [r.run_id for r in results] == [j.request.run_id for j in batch]
    assert all(r.outcome == "previewed" for r in results)
    assert len(overlap) == 2 and set(machine.opened[:2]) == {"101", "202"}
    assert machine.sent.index(first) < machine.sent.index(second)
    assert sorted(machine.opened) == sorted(machine.closed) == ["101", "101", "202", "303"]
    assert pool.runtime().running == pool.runtime().queued == 0
    assert len(journal.batches(machine.root)) == 1
    for job in batch:
        events = timeline(machine.root, job)
        assert all(e.row_number == job.row_number for e in events)
        assert [e.step for e in events] == [
            "queue",
            "prepare",
            "authorize",
            "open",
            "connect",
            "execute",
            "verify",
            "close",
            "finish",
        ]


def test_wait_before_scheduling_and_recheck_before_actual_launch(machine, monkeypatch):
    batch = jobs("101")
    pool = machine.make(2)
    readings = iter([LOW, LOW, READY])
    sample = BUSY
    machine.monitor.read = lambda *, fresh=False: next(readings) if fresh else sample

    def recover(_):
        nonlocal sample
        assert not machine.opened and pool.runtime().blocked_reason == "cpu"
        sample = READY

    monkeypatch.setattr(pool.cancel, "wait", recover)
    results = pool.run(batch)
    assert results[0].outcome == "previewed"
    assert pool.runtime().blocked_reason is None and machine.opened == ["101"]
    events = timeline(machine.root, batch[0])
    waits = [event for event in events if event.step == "resources"]
    assert [e.status for e in waits] == ["queued", "running"]
    assert waits[-1].sequence < next(e.sequence for e in events if e.step == "open")


@pytest.mark.parametrize("during_launch", [False, True])
def test_resource_timeout_never_starts_a_browser(machine, monkeypatch, during_launch):
    batch = jobs("101")
    pool = machine.make(1)
    machine.monitor.read = lambda *, fresh=False: LOW if fresh or not during_launch else READY
    monkeypatch.setattr(dispatcher, "time", SimpleNamespace(monotonic=count().__next__))
    monkeypatch.setattr(dispatcher, "WAIT_SECONDS", 2)
    monkeypatch.setattr(pool.cancel, "wait", lambda _: None)
    result = pool.run(batch)[0]
    assert not machine.opened and not machine.sent
    assert result.outcome == "failed" and result.error_code == "RESOURCE_TIMEOUT"
    last = timeline(machine.root, batch[0])[-1]
    assert last.failed_step == "resources" and last.error_code == result.error_code


@pytest.mark.parametrize("stop_at", ["authorize", "execute"])
def test_cancel_stops_pending_launches_and_preserves_inflight_result(machine, stop_at):
    batch = jobs("101", "102")
    pool = machine.make(1)
    results = pool.run(batch, notify=lambda e: pool.cancel.set() if e.step == stop_at else None)
    launched = stop_at == "execute"
    assert results[0].outcome == ("previewed" if launched else "cancelled")
    assert machine.opened == machine.closed == (["101"] if launched else [])
    assert results[1].outcome == "cancelled" and results[1].error_code == "CANCELLED"
    assert [e.step for e in timeline(machine.root, batch[1])] == ["queue", "finish"]


@pytest.mark.parametrize("limit", [1, 2])
def test_unresolved_cleanup_reserves_capacity_and_blocks_reuse(machine, limit):
    machine.leaks.add("101")
    batch = jobs("101", "101", "202")
    done, duplicate, other = machine.make(limit).run(batch)
    assert done.outcome == "previewed" and done.cleanup and done.failed_step == "close"
    assert timeline(machine.root, batch[0])[-1].needs_check
    assert duplicate.error_code == "CLEANUP" and machine.opened.count("101") == 1
    if limit == 1:
        assert other.error_code == "CLEANUP" and machine.opened == ["101"]
    else:
        assert other.outcome == "previewed"


def test_unexpected_error_after_dispatch_is_unknown_and_never_retried(machine, monkeypatch):
    batch = jobs("101", "202")
    calls = []

    def crash(hub, request, progress, *, on_step, before_open):
        calls.append(request.run_id)
        on_step("execute")
        raise RuntimeError("sensitive browser payload")

    monkeypatch.setattr(workflows, "execute", crash)
    result, next_task = machine.make(1).run(batch)
    assert calls == [batch[0].request.run_id]
    assert result.outcome == "unknown" and "sensitive" not in result.detail
    last = timeline(machine.root, batch[0])[-1]
    assert last.error_code == "INTERNAL" and last.failed_step == "execute" and last.needs_check
    assert next_task.error_code == "CLEANUP"
    assert b"sensitive" not in (machine.root / "client.db").read_bytes()


def test_restart_seals_incomplete_tasks_without_replaying_or_releasing_holds(machine, monkeypatch):
    batch = jobs("101", "202")

    class Shutdown(BaseException):
        pass

    def interrupt(hub, request, progress, *, on_step, before_open):
        storage.set_hold(machine.root, storage.Hold("group", request.code, "marker"))
        on_step("execute")
        raise Shutdown

    monkeypatch.setattr(workflows, "execute", interrupt)
    with pytest.raises(Shutdown):
        machine.make(1).run(batch)
    storage.initialize(machine.root)
    journal.recover(machine.root)
    journal.recover(machine.root)
    active, waiting = [timeline(machine.root, job) for job in batch]
    assert len(active) == 3 and len(waiting) == 2
    assert (
        active[-1].status == "unknown" and active[-1].needs_check and active[-1].failed_step == "execute"
    )
    assert waiting[-1].status == "cancelled" and not waiting[-1].needs_check
    assert active[-1].error_code == waiting[-1].error_code == "INTERRUPTED"
    assert set(storage.holds(machine.root)) == {"101"}
    assert not machine.opened and not machine.sent


def test_long_task_still_counts_against_memory_limit_across_samples(machine, monkeypatch):
    from concurrent.futures import wait as real_wait

    pool = machine.make(4)
    machine.monitor.read = lambda **_: Sample(10, 1024 + 768, 8192)
    batch = jobs("101", "202")
    release = Event()
    waiting = Event()
    polls = 0

    def note(event):
        if event.run_id == batch[0].request.run_id and event.step == "execute":
            waiting.set()
            assert release.wait(4)

    def poll(active, **kwargs):
        nonlocal polls
        polls += 1
        if polls == 1:
            assert waiting.wait(3)
            return set(), set(active)
        release.set()
        assert len(active) == 1
        return real_wait(active, **kwargs)

    monkeypatch.setattr(dispatcher, "wait", poll)
    results = pool.run(batch, notify=note)
    assert all(r.outcome == "previewed" for r in results)
    assert machine.opened == machine.closed == ["101", "202"]
