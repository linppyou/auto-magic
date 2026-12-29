"""Run on synthetic fixtures only. Never print raw driver errors, tab lists or CDP URLs."""

import json
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import BrowserContext, Page, sync_playwright

from client import storage
from client.hubstudio import Environments

from .fixture import CONTROL, form_html, serve
from .package import (
    CACHE,
    NAME,
    SHA256,
    UPSTREAM,
    URL,
    VERSION,
    WEB_URL,
    WORKFLOW,
    download,
    extract,
)


class CheckFailed(Exception):
    pass


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def report(**items):
    print(json.dumps(items, ensure_ascii=False), flush=True)


def find_page(context: BrowserContext, before: set[Page], url: str, driver: Page) -> Page:
    # At the page event Chromium may still expose an empty URL. Wait for the exact navigation.
    deadline = time.monotonic() + 16
    while time.monotonic() < deadline:
        pages = [p for p in context.pages if p not in before and p.url == url]
        if pages:
            require(len(pages) == 1, "检测到重复预览。")
            return pages[0]
        driver.wait_for_timeout(100)
    raise CheckFailed("未检测到目标页面，请检查扩展、内核及页面访问权限。")


def extension_origin(context: BrowserContext, expected: str) -> str:
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        for worker in context.service_workers:
            if not worker.url.startswith("chrome-extension://") or not worker.url.endswith(
                "/background.bundle.js"
            ):
                continue
            manifest = worker.evaluate("chrome.runtime.getManifest()")
            if manifest["name"] == expected and manifest["version"] == VERSION:
                report(extension=expected, version=manifest.get("version_name", VERSION))
                return worker.url.rsplit("/", 1)[0]
        if context.pages:
            context.pages[0].wait_for_timeout(150)
        else:
            context.wait_for_event("page", timeout=10000)
    raise CheckFailed("未发现匹配的扩展服务进程。")


def verify(page, values):
    page.locator('output[data-ready="true"]').wait_for(timeout=12000)
    fields = page.locator("#am-preview input")
    require(fields.count() == len(values), "表单字段数量不符。")
    for index, value in enumerate(values):
        field = fields.nth(index)
        require(field.input_value() == value, "表单内容不匹配。")
        for event in ("input", "change"):
            require(field.get_attribute(f"data-{event}") == "true", "表单事件缺失。")
    require(page.locator("form,button").count() == 0, "测试表单包含意外的提交控件。")


def reference(context, url):
    page = context.new_page()
    page.goto(url)
    values = ["AM-1000", "演示成员一"]
    for selector, value in zip(("#business_key", "#display_name"), values, strict=True):
        field = page.locator(selector)
        field.fill(value)
        field.blur()
    verify(page, values)
    page.close()
    report(playwright_control=True)


def preview(context: BrowserContext, *, local=False, screenshots: Path | None = None):
    context.set_default_timeout(12000)
    origin = extension_origin(context, NAME)
    writes = []
    gets = []

    def fixture(route):
        if route.request.method != "GET":
            writes.append(1)
            route.abort()
            return
        gets.append(route.request.url)
        route.fulfill(content_type="text/html; charset=UTF-8", body=form_html())

    control_url = "https://forms.example.test" + CONTROL
    context.route(WEB_URL, fixture)
    context.route(control_url, fixture)
    launcher = context.new_page()
    launcher.goto(origin + "/auto-magic.html")
    binding = launcher.evaluate("""async () => {
        if (!globalThis.browser?.storage?.local) return 'polyfill';
        const area = browser.storage.local;
        await area.get('isFirstTime');
        const read = area.get;
        try { await read('isFirstTime'); return 'ok'; }
        catch (e) { return e.message.includes('StorageArea') ? 'StorageArea' : 'other'; }
    }""")
    report(detached_storage_method=binding)
    launcher.locator("#key").fill("invalid")
    require(not launcher.locator("form").evaluate("form => form.checkValidity()"), "非法编号未受限。")
    report(stage="fixture")
    control = context.new_page()
    control.goto(control_url)
    control.locator("#business_key").fill("unchanged")
    control.locator("#display_name").fill("control")
    cases = [
        ("", origin + "/form.html", ["AM-1001", "演示成员一"]),
        ("", origin + "/form.html", ["AM-1002", "演示成员二"]),
        ("web", WEB_URL, ["AM-1003", "演示成员一"]),
    ]
    if local:
        cases.append(("local", URL, ["AM-1004", "演示成员二"]))
    completed = []
    for mode, url, values in cases:
        label = mode or "offline"
        report(stage=label)
        launcher.goto(origin + "/auto-magic.html" + (f"?target={mode}" if mode else ""))
        launcher.locator("#key").fill(values[0])
        launcher.locator("#name").select_option(label=values[1])
        before = set(context.pages)
        launcher.locator("button").click()
        form = find_page(context, before, url, launcher)
        control.bring_to_front()
        verify(form, values)
        require(
            control.locator("#business_key").input_value() == "unchanged"
            and control.locator("#display_name").input_value() == "control",
            "无关标签被改写。",
        )
        require(sum(p not in before and p.url == url for p in context.pages) == 1, "预览被重复触发。")
        completed.append((form, values))
        report(automa=label, fields=2, events=True, isolation=True)
        if screenshots and mode != "local":
            screenshots.mkdir(parents=True, exist_ok=True)
            # Capture only the verified synthetic form, never a browser window or unrelated tab.
            form.locator("main").screenshot(path=screenshots / f"{label}.png")
    for page, values in completed:
        verify(page, values)
        page.close()
    require(gets.count(WEB_URL) == 1, "外部测试页面请求数不符。")
    launcher.goto(origin + "/auto-magic.html")
    before = set(context.pages)
    report(stage="editor")
    launcher.locator("#editor").click()
    editor = find_page(context, before, origin + "/newtab.html#/workflows", launcher)
    editor.bring_to_front()
    # Automa hides the sidebar and its "New workflow" button below the lg breakpoint.
    report(stage="editor-heading", narrow=editor.evaluate("innerWidth < 1024"))
    editor.get_by_role("heading", name="工作流", exact=True).first.wait_for()
    report(stage="editor-card")
    card = editor.locator('[data-workflow="auto-magic-example"]')
    card.wait_for()
    require("Auto Magic" in card.inner_text(), "未发现打包的试跑示例。")
    card.hover()
    before = set(context.pages)
    report(stage="editor-run", visible=card.locator("button").first.is_visible())
    card.locator("button").first.click()
    report(stage="editor-result")
    form = find_page(context, before, origin + "/form.html", launcher)
    verify(form, ["AM-0001", "演示成员一"])
    report(chinese_editor=True, example=True)
    for page in (form, editor, launcher, control):
        page.close()
    report(stage="reference")
    reference(context, WEB_URL)
    context.unroute(WEB_URL, fixture)
    context.unroute(control_url, fixture)
    require(not writes, "收到意外写入请求。")
    report(web_fixture="playwright.route", write_requests=len(writes))


def native(context: BrowserContext):
    """Exercise the release without modifying any extension file or storage directly."""
    start = context.pages[0]
    origin = extension_origin(context, "Automa")
    page = find_page(context, set(), origin + "/newtab.html#/welcome", start)
    page.goto(origin + "/newtab.html#/settings")
    language = page.locator("#languages select")
    language.wait_for()
    for locale in ("zh", "zh-TW"):
        require(language.locator(f'option[value="{locale}"]').count() == 1, "缺少中文语言选项。")
    report(native_chinese_options=True)
    page.goto(origin + "/newtab.html#/workflows")
    page.locator("button.rounded-l-none").first.click()
    with page.expect_file_chooser() as picker:
        page.get_by_text("Import workflow", exact=True).first.click()
    picker.value.set_files(WORKFLOW)
    card = page.locator("[data-workflow]").filter(has_text="Auto Magic").first
    card.hover()
    before = set(context.pages)
    card.locator("button").first.click()
    try:
        form = find_page(context, before, URL, page)
        verify(form, ["AM-0001", "演示成员一"])
        report(native_import=True, native_form=True)
    except CheckFailed:
        detached = page.evaluate("""async () => {
          const area = globalThis.browser?.storage.local;
          if (!area) return false;
          await area.get('isFirstTime');
          const read = area.get;
          try { await read('isFirstTime'); return false; }
          catch (e) { return e.message.includes('StorageArea'); }
        }""")
        report(native_import=True, native_form=False, storage_binding_error=detached)
        raise


def run(
    archive: Path, digest: str, *, environment=None, baseline=False, screenshots=None, interactive=False
):
    if baseline:
        require(not environment, "原版只在独立临时浏览器测试。")
        data = download(CACHE / "native.zip", UPSTREAM, SHA256)
        digest = SHA256
    else:
        data = archive.read_bytes()
    with TemporaryDirectory(prefix="auto-magic-") as folder, sync_playwright() as pw:
        # Hubstudio launches in the signed-in desktop. Keep the verified extension
        # outside Python's private temporary directory, even after a late response.
        extension = (
            CACHE / "extensions" / f"preview-{digest[:16]}"
            if environment
            else Path(folder) / "extension"
        )
        extract(data, extension, digest, native=baseline)
        report(sha256=digest, playwright=version("playwright"))
        if environment:
            # Keep ownership evidence if the Local API fails late. No CDP endpoint is persisted.
            state = CACHE / "hub" / environment
            storage.initialize(state)
            hub = Environments(state)
            hub.api.list_timeout = 90
            if not storage.is_idle(state):
                hub.refresh(manual=True)
            report(stage="preflight", environment=environment)
            with hub.preview_session(environment, extension) as port:
                browser = pw.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{port}", timeout=15000, no_defaults=True
                )
                report(environment=environment, chromium=browser.version, owned=True)
                context = browser.contexts[0]
                if interactive:
                    origin = extension_origin(context, NAME)
                    if not any(p.url == origin + "/auto-magic.html" for p in context.pages):
                        context.new_page().goto(origin + "/auto-magic.html")
                    input("请在浏览器中试用，回到终端按回车关闭本次环境。")
                else:
                    preview(context, screenshots=screenshots)
                report(stage="closing")
            report(closed=storage.is_idle(state))
        else:
            with serve() as site:
                context = pw.chromium.launch_persistent_context(
                    str(Path(folder) / "profile"),
                    channel="chromium",
                    headless=True,
                    args=[
                        f"--load-extension={extension}",
                        f"--disable-extensions-except={extension}",
                        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                    ],
                )
                try:
                    report(chromium=context.browser.version)
                    if baseline:
                        native(context)
                    else:
                        preview(context, local=True, screenshots=screenshots)
                    require(not site.writes, "本机表单收到写请求。")
                finally:
                    context.close()
