"""Opt-in integration against a clean Chromium profile, never the user's Hubstudio."""

import os
from uuid import uuid4

import pytest

from client import storage, workflows
from client.hubstudio import Environments
from client.hubstudio.api import Status
from client.workflows import bundle, transport


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1",
    reason="requires local Chrome for Testing and built extension",
)
def test_python_executor_owns_real_browser_socket_and_releases_profile(tmp_path):
    """Stand in only for Hubstudio's Local API. Use a real process, socket, worker and form."""
    from playwright.sync_api import sync_playwright

    from client import executor
    from client.tasks import journal
    from client.tasks.sheets import Job

    storage.initialize(tmp_path)
    job = workflows.Request("123", "registration", "AM-4422", "本机调试")
    hub = Environments(tmp_path)
    profile = tmp_path / "browser"
    with sync_playwright() as pw:

        class LocalBrowser:
            config = storage.HubSettings()
            groups = {}
            context = None

            def authorize_environment(self, code, expected_team):
                assert code == job.code
                return expected_team

            def statuses(self, codes):
                assert list(codes) == [job.code]
                # Some Local API versions omit PID. Require independent discovery.
                return {job.code: Status("0" if self.context else "3")}

            def start(self, code, marker, *, extension):
                assert code == job.code and not self.context
                self.context = pw.chromium.launch_persistent_context(
                    str(profile),
                    channel="chromium",
                    headless=True,
                    args=[
                        marker,
                        "--remote-debugging-port=0",
                        f"--load-extension={extension}",
                        f"--disable-extensions-except={extension}",
                    ],
                )
                return int((profile / "DevToolsActivePort").read_text().splitlines()[0])

            def stop(self, code, *, guard):
                assert code == job.code and guard()
                self.context.close()
                self.context = None

        hub.api = LocalBrowser()
        try:
            (first,) = journal.enqueue(tmp_path, [Job(1, job)], storage.profile(tmp_path))
            result = executor.run_one(hub, job, first)
            assert result.outcome == "previewed", result.detail
            assert not result.cleanup and not hub.api.context and storage.is_idle(tmp_path)
            timeline = [e.step for e, _ in journal.timeline(tmp_path, job.run_id)]
            assert timeline == [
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
        finally:
            if hub.api.context:
                hub.api.context.close()


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1",
    reason="requires local Chrome for Testing and built extension",
)
def test_actual_extension_returns_readback_and_rejects_replay(tmp_path):
    from playwright.sync_api import sync_playwright

    directory = bundle.prepare(tmp_path)
    profile = tmp_path / "profile"
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile),
            channel="chromium",
            headless=True,
            args=[
                "--remote-debugging-port=0",
                f"--load-extension={directory}",
                f"--disable-extensions-except={directory}",
            ],
        )
        try:
            from playwright.sync_api import expect

            page = context.new_page()
            page.goto(f"chrome-extension://{bundle.EXTENSION_ID}/auto-magic.html")
            expect(page.get_by_role("heading", name="表单试跑")).to_be_visible()
            worker = (
                context.wait_for_event(
                    "serviceworker", predicate=lambda target: target.url == transport.WORKER
                )
                if not context.service_workers
                else context.service_workers[0]
            )
            assert worker.evaluate("typeof globalThis.autoMagicRun") == "function"
            port = int((profile / "DevToolsActivePort").read_text().splitlines()[0])

            def guard():
                return None

            for index, (flow, group) in enumerate([("registration", ""), ("grouped", "体验组")]):
                job = workflows.Request("123", flow, f"AM-200{index}", "试跑成员", group)
                request = job.payload()
                response = transport.dispatch(port, request, guard)
                fields = workflows.verify(job, response)
                context.pages[0].wait_for_timeout(100)
                forms = [
                    p
                    for p in context.pages
                    if p.url == f"chrome-extension://{bundle.EXTENSION_ID}/form.html"
                ]
                assert len(forms) == index + 1
                for key, value in fields.items():
                    assert forms[-1].locator(f"#{key}").input_value() == value
                assert transport.dispatch(port, request, guard)["status"] == "rejected"
            assert forms[0].locator("#display_name").input_value() == "试跑成员"
            bad = {
                **request,
                "run_id": uuid4().hex,
                "inputs": {**request["inputs"], "extra": "not allowed"},
            }
            assert transport.dispatch(port, bad, guard)["status"] == "rejected"
        finally:
            context.close()


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1",
    reason="requires local Chrome for Testing and built extension",
)
def test_editor_opens_new_tab_and_explains_rejected_runs(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from deploy.automa.check import find_page

    extension = bundle.prepare(tmp_path)
    origin = f"chrome-extension://{bundle.EXTENSION_ID}"
    with (
        sync_playwright() as pw,
        pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"),
            channel="chromium",
            headless=True,
            viewport={"width": 1260, "height": 830},
            args=[f"--load-extension={extension}", f"--disable-extensions-except={extension}"],
        ) as context,
    ):
        launcher = context.new_page()
        launcher.goto(origin + "/auto-magic.html")
        before = set(context.pages)
        launcher.get_by_role("link", name="工作流编辑器", exact=False).click()
        editor = find_page(context, before, origin + "/newtab.html#/workflows", launcher)
        editor.set_viewport_size({"width": 1260, "height": 830})
        editor.get_by_role("button", name="新建工作流", exact=True).click()
        editor.get_by_placeholder("名称", exact=True).fill("新标签页验收")
        editor.get_by_role("button", name="添加", exact=True).click()
        nodes = editor.locator(".vue-flow__node")
        expect(nodes).to_have_count(1)
        trigger = nodes.filter(has_text="触发器")
        editor.locator("#search-input input").fill("新建标签页")
        palette = editor.locator('[draggable="true"]').filter(has_text="新建标签页")
        palette.drag_to(editor.locator(".vue-flow__pane"), target_position={"x": 465, "y": 185})
        expect(nodes).to_have_count(2)
        tab = nodes.filter(has_text="新建标签页")
        run = editor.get_by_role("button", name="执行", exact=True)
        save = editor.get_by_role("button", name="保存", exact=True)
        dirty = save.locator(".animate-ping")

        save.click()
        expect(dirty).to_be_hidden()
        run.click()
        expect(editor.get_by_text("请将「触发器」的输出端连到「新建标签页」的输入端。")).to_be_visible()

        trigger.locator(".vue-flow__handle.source").drag_to(tab.locator(".vue-flow__handle.target"))
        expect(editor.locator(".vue-flow__edge")).to_have_count(1)
        save.click()
        expect(dirty).to_be_hidden()
        run.click()
        expect(editor.get_by_text("请在「新建标签页」填写完整的", exact=False)).to_be_visible()

        tab.dblclick()
        editor.locator("#new-tab-url").fill("about:blank")
        expect(dirty).to_be_visible()
        run.click()
        expect(editor.get_by_text("请先保存工作流再执行。")).to_be_visible()
        save.click()
        expect(dirty).to_be_hidden()
        before = set(context.pages)
        run.click()
        blank = find_page(context, before, "about:blank", editor)
        assert blank not in before
