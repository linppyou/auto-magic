"""Exercise the packaged extension and local executor with a synthetic Ads site."""

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from test_ads import TARGET, request
from test_ads import device as device
from test_server import device_login, login
from test_server import system as system

from client.ads_browser import Bridge, _browser_endpoint
from client.ads_flow import Flow
from client.ads_state import Checkpoint, find
from client.workflows import bundle
from client.workflows.transport import Unconfirmed
from contracts.ads_catalog import normalize_graph

pytestmark = pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1", reason="needs temporary Chromium and the built ZIP"
)

SITE = """
<header><account-ids style="display:none">
  <div class="account-info" title="123-456-7890 Ads">Account</div>
  <div class="email">member@example.test</div></account-ids></header>
<awsm-breadcrumbs><div role="button" id="breadcrumbs">Create your first campaign</div></awsm-breadcrumbs>
<main></main>
<script>
const pages = {
  business: '<h1>About your business</h1><label>Enter your business name (optional)<input type="text"></label>' +
    '<label>Enter a web page URL*<input id="website" type="text"></label><button>Next</button>',
  review: '<business-insights-view><div><h2>Describe what makes your business unique</h2><textarea>Delete</textarea>' +
    '<h2>What specific products or services are you advertising in this campaign?</h2>' +
    '<input value="delete"><material-chip>Product<button aria-label="Remove Product">×</button></material-chip>' +
    '<section><h2>Select web pages to get relevant image suggestions for your ads</h2>' +
    '<input type="checkbox" checked><input type="checkbox" checked></section></div></business-insights-view>' +
    '<input id="unrelated" type="checkbox" checked><button>Next</button>',
  link: '<h2>Link more accounts</h2><button>Skip</button><button>Next</button>',
  goal: '<h2>Choose a goal</h2><button>Set up an account only</button>',
  leave: '<h1>Leave campaign creation?</h1><button>Cancel</button><button>Leave campaign creation</button>',
  settings: '<h1>Confirm your account settings</h1>' +
    '<select aria-label="Billing country"><option>Canada</option><option>United States</option></select>' +
    '<select aria-label="Time zone"><option>Other</option><option>(GMT-08:00) Los Angeles Time</option></select>' +
    '<select aria-label="Currency"><option>EUR</option><option>US Dollar (USD $)</option></select><button>Continue</button>',
  profile: '<h2>Create a payments profile</h2><input aria-label="Legal name"><input aria-label="Zip code"><button>Create</button>',
  payment: '<input aria-label="Card number"><input aria-label="MM/YY"><input aria-label="CVC"><button>Save</button>',
  billing: '<p>Payment method saved</p><label><input type="checkbox">I agree to the Google Ads Terms</label><button>Submit</button>',
  created: '<h1>Your account was created</h1><button>Continue</button>',
  tag: '<h1>Google Tag</h1><button>Set up later</button>',
  verification: '<h1>Advertiser verification</h1><button>Start task for EU political ads</button>',
  identity: '<h1>Do you plan to run European Union political ads?</h1><label><input type="radio">Yes</label>' +
    '<label><input type="radio">No</label><button>Submit answer</button>',
  proof: '<h1>Identity documents</h1><input type="file" aria-label="Passport"><button>Submit</button>',
  verified: '<h1>Advertiser verification completed</h1>',
};
const main = document.querySelector('main');
window.steps = [];
document.querySelector('#breadcrumbs').onclick = () => window.steps.push(['breadcrumbs', false]);
window.render = key => {
  main.innerHTML = pages[key];
  if (key === 'verification') history.replaceState({}, '', '/aw/policy/account');
  main.onclick = event => {
    const target = event.target;
    if (target.closest('material-chip')) {
      target.closest('material-chip').remove();
      return;
    }
    if (target.tagName !== 'BUTTON') return;
    let ok = true;
    if (key==='business') ok=main.querySelector('#website').value==='https://test.com/'
      && !main.querySelector('input').value;
    if (key==='review') ok=!main.querySelector('textarea').value && !main.querySelector('input').value
      && !main.querySelector('material-chip') && !main.querySelector('section :checked') && main.querySelector('#unrelated').checked;
    if (key==='link') ok=target.innerText==='Skip';
    if (key==='leave') ok=target.innerText==='Leave campaign creation';
    if (key==='settings') ok=[...main.querySelectorAll('select')].every(el=>el.selectedIndex===1);
    if (key==='profile'||key==='payment') ok=[...main.querySelectorAll('input')].every(el=>el.value.length);
    if (key==='billing') ok=main.querySelector('input').checked;
    if (key==='identity') ok=main.querySelectorAll('input')[1].checked;
    if (key==='proof') ok=main.querySelector('input').files.length===1;
    window.steps.push([key,!!ok]);
    const keys=Object.keys(pages);
    window.render(keys[keys.indexOf(key)+1]);
  };
};
window.render('business');
</script>
"""


@pytest.fixture
def browser_session(tmp_path):
    from playwright.sync_api import sync_playwright

    extension = bundle.prepare(tmp_path)
    user_dir = tmp_path / "profile"
    with (
        sync_playwright() as pw,
        pw.chromium.launch_persistent_context(
            str(user_dir),
            channel="chromium",
            headless=os.environ.get("AM_AUTOMA_HEADED") != "1",
            viewport={"width": 1280, "height": 840},
            args=[
                "--remote-debugging-port=0",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                f"--load-extension={extension}",
                f"--disable-extensions-except={extension}",
                *(["--disable-gpu"] if os.name == "nt" else []),
            ],
        ) as context,
    ):
        context.route(re.compile(r"^https?://"), lambda route: route.abort())
        context.route(
            "https://ads.google.com/**", lambda route: route.fulfill(content_type="text/html", body=SITE)
        )
        yield context, user_dir


@pytest.fixture
def chromium(browser_session):
    context, user_dir = browser_session
    ready_by = time.monotonic() + 45
    while True:
        try:
            port = int((user_dir / "DevToolsActivePort").read_text().splitlines()[0])
            _browser_endpoint(port)
            break
        except (OSError, httpx.HTTPError, IndexError, KeyError, ValueError):
            if time.monotonic() >= ready_by:
                raise
            context.pages[0].wait_for_timeout(250)
    with closing(Bridge(port, lambda: None)) as bridge:
        yield context, bridge


@pytest.fixture
def editor_chromium(browser_session):
    """Drive the editor's real broker without a second CDP connection."""
    context, _ = browser_session
    control = context.new_page()
    control.goto(f"chrome-extension://{bundle.EXTENSION_ID}/auto-magic.html", timeout=90000)
    control.wait_for_function("typeof globalThis.autoMagicAds === 'function'", timeout=60000)

    def send(operation, **fields):
        return control.evaluate(
            "command => globalThis.autoMagicAds(command)", {"op": operation, **fields}
        )

    return context, SimpleNamespace(send=send)


def prepared_tab(context):
    page = context.new_page()
    page.goto("https://ads.google.com/aw/signup/aboutyourbusiness")
    page.wait_for_selector("main button")
    worker = context.service_workers[0]
    tab = worker.evaluate("""async () => {
      for (const tab of await chrome.tabs.query({})) {
        const frames = await chrome.webNavigation.getAllFrames({tabId:tab.id});
        if (frames?.some(frame=>frame.url.startsWith('https://ads.google.com/aw/signup/'))) return tab.id;
      }
    }""")
    assert tab
    return page, tab


def test_recover_intro_adopts_the_restored_business_tab_without_restarting(chromium, device):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    graph = normalize_graph(
        {
            "schemaVersion": 2,
            "nodes": [
                {"id": "manual", "label": "trigger", "data": {"type": "manual"}},
                {
                    "id": "fill",
                    "label": "ads-action",
                    "data": {
                        "control": "business.website",
                        "label": "Enter a web page URL*",
                    },
                },
            ],
            "edges": [
                {
                    "source": "manual",
                    "target": "fill",
                    "sourceHandle": "manual-output-1",
                    "targetHandle": "fill-input-1",
                }
            ],
        }
    )
    task = request("create", cid="", website_url="test.com")
    record = Checkpoint(device.root, device.profile.device_id, task, "1.0.0", graph, False)
    record.state.update(
        marker="old-browser",
        tab=tab + 1000,
        cid=TARGET["cid"],
        pending="nav:intro",
        intro_recovery_marker="new-browser",
    )
    record.begin()
    page_count = len(context.pages)
    calls = []

    def send(op, **data):
        calls.append((op, data))
        data.pop("allow_login", None)
        return bridge.send(op, **data)

    runner = Flow(record, SimpleNamespace(send=send), lambda *_: None, lambda: False)
    result, _ = runner.recover_intro("new-browser")
    assert result == "completed" and record.state["tab"] == tab
    assert record.state["completed_navigation"] == ["nav:intro"]
    assert (
        len(context.pages) == page_count
        and page.locator("#website").input_value() == "https://test.com/"
    )
    assert calls[0][0] == "recover-intro" and calls[1][1]["request"]["mode"] == "check"
    writes = [
        data["request"] for op, data in calls if op == "page" and data["request"]["action"] != "read"
    ]
    assert [write["expectedStage"] for write in writes] == ["business"]
    assert not page.evaluate("steps.length")  # No form navigation in this one-node workflow.


def test_first_signup_waits_on_the_original_ads_chooser_tab(chromium, device):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    pages_before = len(context.pages)
    chooser = "https://ads.google.com/nav/selectaccount"
    business = "https://ads.google.com/aw/signup/aboutyourbusiness"
    existing = "https://ads.google.com/aw/overview?ocid=1234567890"
    visits = []

    def serve_existing(route):
        visits.append(True)
        route.abort()

    context.route(existing, serve_existing)
    context.route(
        chooser,
        lambda route: route.fulfill(
            content_type="text/html",
            body=f"""<h1>Select a Google Ads account</h1>
            <a href="{existing}">Existing account 123-456-7890</a>
            <script>window.redirect = () => setTimeout(() => location.assign({json.dumps(business)}), 50);
            </script>""",
        ),
    )
    page.goto(chooser)
    graph = normalize_graph(
        {
            "schemaVersion": 2,
            "nodes": [
                {"id": "manual", "label": "trigger", "data": {"type": "manual"}},
                {
                    "id": "fill",
                    "label": "ads-action",
                    "data": {
                        "control": "business.website",
                        "label": "Enter a web page URL*",
                    },
                },
            ],
            "edges": [
                {
                    "source": "manual",
                    "target": "fill",
                    "sourceHandle": "manual-output-1",
                    "targetHandle": "fill-input-1",
                }
            ],
        }
    )
    task = request("create", cid="", website_url="test.com")
    record = Checkpoint(device.root, device.profile.device_id, task, "1.0.0", graph, True)
    record.state["tab"] = tab
    record.begin()
    observed = []

    def send(operation, **data):
        result = bridge.send(operation, **data)
        action = data.get("request", {}).get("action")
        observed.append((operation, action, result.get("stage"), result.get("documentId")))
        return result

    def progress(_, message):
        if "等待 Ads 账号选择页" in message:
            page.evaluate("window.redirect()")

    flow = Flow(
        record,
        SimpleNamespace(send=send),
        progress,
        lambda: False,
        sleep=lambda seconds: page.wait_for_timeout(seconds * 1000),
    )
    assert flow.run()[0] == "completed"
    assert record.state["tab"] == tab and len(context.pages) == pages_before
    assert page.url == business and page.locator("#website").input_value() == "https://test.com/"
    assert not visits
    assert observed[1][:3] == ("page", "read", "accounts")
    assert observed[1][3] != next(row[3] for row in observed if row[2] == "business")
    assert [action for _, action, _, _ in observed if action not in (None, "read")] == ["advance"]


@pytest.mark.parametrize(
    ("site_label", "aria_label"),
    [("Campaign destination", ""), ("Enter a web page URL*", "Enter a web page URL, required")],
    ids=["custom-label", "visible-label-with-aria"],
)
def test_editable_standalone_fill_then_click_changes_real_controls(
    chromium, device, site_label, aria_label
):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate(
        """([siteLabel, ariaLabel]) => {
        document.querySelector('main h1').textContent = ariaLabel
            ? 'What’s your business name?' : 'Tell us about your business';
        const website = document.querySelector('#website');
        website.parentElement.firstChild.textContent = siteLabel;
        if (ariaLabel) website.setAttribute('aria-label', ariaLabel);
        const next = document.querySelector('main button');
        next.onclick = () => { window.chosenButton = 'Next'; };
        const alternate = next.cloneNode(true);
        alternate.textContent = 'Continue';
        alternate.onclick = () => { window.chosenButton = 'Continue'; };
        next.after(alternate);
    }""",
        [site_label, aria_label],
    )
    nodes = [
        {"id": "manual", "label": "trigger", "data": {"type": "manual"}},
        {
            "id": "fill-site",
            "label": "ads-action",
            "data": {"control": "business.website", "label": site_label},
        },
        {
            "id": "click-alternate",
            "label": "ads-action",
            "data": {"control": "business.next", "label": "Continue"},
        },
    ]
    edges = [
        {
            "source": start["id"],
            "target": end["id"],
            "sourceHandle": start["id"] + "-output-1",
            "targetHandle": end["id"] + "-input-1",
        }
        for start, end in zip(nodes, nodes[1:])
    ]
    graph = normalize_graph({"schemaVersion": 2, "nodes": nodes, "edges": edges})
    task = request("create", website_url="test.com")
    record = Checkpoint(device.root, device.profile.device_id, task, "0.0.0", graph, True)
    record.state["tab"] = tab
    record.begin()
    assert Flow(record, bridge, lambda *_: None, lambda: False).run()[0] == "completed"
    assert page.evaluate("window.chosenButton") == "Continue"
    assert page.evaluate("window.steps") == [["business", True]]


@pytest.mark.parametrize("editable", [False, True], ids=["legacy", "editable"])
def test_complete_mock_signup_chromium(chromium, device, editable):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate("""() => {
        document.querySelector('main h1').textContent = 'What’s your business name?';
        document.querySelector('#website').setAttribute('aria-label', 'Enter a web page URL, required');
    }""")
    data = request(
        "create",
        ["settings", "save_payment", "submit_billing", "terms", "submit_identity"],
        website_url="test.com",
        billing={
            "name": "Sample User",
            "zip": "90210",
            "card_number": "0000000000000000",
            "expiry": "12/35",
            "cvv": "000",
        },
        identity={
            "eu_political": False,
            "document_type": "passport",
            "front": {
                "mimeType": "image/png",
                "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFAwIAAOduhQAAAABJRU5ErkJggg==",
            },
        },
    )
    graph = normalize_graph({**device.graph, "schemaVersion": 2}) if editable else device.graph
    checkpoint = Checkpoint(device.root, device.profile.device_id, data, "1.2.3", graph, False)
    checkpoint.state["tab"] = tab
    checkpoint.begin()
    checkpoint.state["pending"] = "nav:intro"
    checkpoint.save("等待确认介绍页后的跳转", "unknown")
    original = Checkpoint.restore(device.root, find(device.root, checkpoint.owner, data.task_id))
    seen = set()
    now = [1000.0]

    def tick(seconds):
        now[0] += seconds
        page.wait_for_timeout(5)

    flow = Flow(
        original,
        bridge,
        lambda step, msg: seen.add(step),
        lambda: False,
        clock=lambda: now[0],
        sleep=tick,
    )
    status, _ = flow.run()
    assert status == "verified"
    assert seen == {
        "ads_target",
        "ads_business",
        "ads_settings",
        "ads_billing",
        "ads_verification",
        "ads_review",
    }
    assert page.evaluate("steps.length") == 14
    assert page.evaluate("steps.every(([key,ok])=>ok)")
    assert original.state["used"] == [
        "settings",
        "billing.profile",
        "payment.card",
        "terms",
        "billing.submit",
        "identity.eu",
        "identity.front",
        "identity.document",
    ]
    assert "nav:intro" in original.state["completed_navigation"]
    assert not original.state.get("pending")


def open_editor(context, bridge):
    launcher = context.pages[0]
    response = bridge.send("admin", environment="10001")
    assert response["editor"]
    for _ in range(50):
        launcher.wait_for_timeout(100)
        editor = next((p for p in context.pages if "/newtab.html#" in p.url), None)
        if editor:
            break
    assert editor
    editor.set_viewport_size({"width": 1920, "height": 920})
    return editor, response["editor"]


def test_editor_export_and_draft_parameters(editor_chromium):
    from playwright.sync_api import expect

    context, bridge = editor_chromium
    editor, editor_id = open_editor(context, bridge)
    run = editor.locator('button[aria-label="执行"],button[aria-label="Execute"]')
    expect(editor.locator(".vue-flow__edge")).to_have_count(6)
    editor.locator('[data-block-id="ads-review"] .block-base__content').dblclick()
    editor.get_by_label("审核查询间隔（秒）").fill("20")
    editor.get_by_role("button", name="保存", exact=True).click()
    run.click()
    dialog = editor.locator("#am-ads-editor")
    expect(dialog).to_be_visible()
    dialog.locator("[name=email]").fill(TARGET["email"])
    with editor.expect_download() as export:
        dialog.get_by_role("button", name="导出发布文件").click()
    data = export.value.path().read_text()
    assert TARGET["email"] not in data
    assert normalize_graph(json.loads(data))["nodes"][-1]["data"] == {"intervalSeconds": 20}
    dialog.get_by_role("button", name="在当前环境运行").click()
    editor.wait_for_timeout(200)
    task = bridge.send("take", editor=editor_id)["job"]
    assert task["task"]["params"]["email"] == TARGET["email"]
    assert normalize_graph(task["graph"]) == normalize_graph(json.loads(data))
    assert bridge.send("notify", value={"done": True, "message": "已完成只读查询"})["connected"]
    expect(dialog.locator("[name=email]")).to_have_value("")
    stored = editor.evaluate("async () => JSON.stringify(await chrome.storage.local.get(null))")
    assert TARGET["email"] not in stored


def test_native_editor_saves_and_exports_reordered_ads_actions(editor_chromium, request):
    from playwright.sync_api import expect

    context, bridge = editor_chromium
    editor, editor_id = open_editor(context, bridge)
    nodes = editor.locator(".vue-flow__node")
    edges = editor.locator(".vue-flow__edge")
    expect(nodes).to_have_count(7)
    expect(edges).to_have_count(6)

    def block(code):
        return editor.locator(f'[data-block-id="{code}"]')

    for code in ("ads-target", "ads-settings", "ads-billing", "ads-verification"):
        block(code).locator(".block-base__content").hover()
        block(code).get_by_title("Delete block", exact=True).click()
    expect(nodes).to_have_count(3)
    expect(edges).to_have_count(0)

    editor.locator("#search-input input").fill("Ads 页面动作")
    palette = editor.locator('[draggable="true"]').filter(has_text="Ads 页面动作")
    palette.drag_to(editor.locator(".vue-flow__pane"), target_position={"x": 700, "y": 320})
    expect(nodes).to_have_count(4)
    action = nodes.filter(has_text="Ads 页面动作")
    action.locator(".block-base__content").dblclick()
    editor.get_by_role("combobox", name="页面动作", exact=True).select_option("goal.account")
    editor.get_by_label("仅设置账号选项的网页名称").fill("Account only")

    business = block("ads-business")
    business.locator(".block-base__content").dblclick()
    editor.get_by_label("网站地址输入框的网页名称").fill("Business website")
    editor.get_by_label("网站页下一步按钮的网页名称").fill("Proceed")

    def connect(source, target):
        source.locator(".vue-flow__handle.source").drag_to(target.locator(".vue-flow__handle.target"))

    connect(block("trigger"), block("ads-review"))
    connect(block("ads-review"), business)
    connect(business, action)
    expect(edges).to_have_count(3)
    save = editor.get_by_role("button", name="保存", exact=True)
    expect(save.locator(".animate-ping")).to_be_visible()
    save.click()
    expect(save.locator(".animate-ping")).to_be_hidden()
    editor.reload()
    expect(nodes).to_have_count(4)
    expect(edges).to_have_count(3)
    business.locator(".block-base__content").dblclick()
    expect(editor.get_by_label("网站地址输入框的网页名称")).to_have_value("Business website")
    expect(editor.get_by_label("网站页下一步按钮的网页名称")).to_have_value("Proceed")

    assert not bridge.send("take", editor=editor_id).get("closed")
    editor.get_by_role("button", name="执行", exact=True).click()
    with editor.expect_download() as exported:
        editor.get_by_role("button", name="导出发布文件").click()
    assert exported.value.suggested_filename == "ads-onboarding.automa.json"
    raw = exported.value.path().read_bytes()
    downloaded = json.loads(raw)
    graph = normalize_graph(downloaded)
    assert graph["schemaVersion"] == 2
    assert [node["label"] for node in graph["nodes"]] == [
        "trigger",
        "ads-review",
        "ads-business",
        "ads-action",
    ]
    assert graph["nodes"][2]["data"] == {
        "actions": {"business.website": "Business website", "business.next": "Proceed"}
    }
    assert graph["nodes"][3]["data"] == {"control": "goal.account", "label": "Account only"}

    if target := os.environ.get("AM_AUTOMA_CAPTURE_EXPORT"):
        Path(target).write_bytes(raw)
    else:
        assert_published_editor_export(request.getfixturevalue("system"), downloaded)


def assert_published_editor_export(system, downloaded):
    graph = normalize_graph(downloaded)
    http = system[0]
    login(http)
    publication = http.post(
        "/api/v1/admin/workflows/ads-onboarding/publish",
        json={"graph": downloaded, "version": "2.0.0", "expected_revision": 0},
    )
    assert publication.status_code == 200, publication.text
    _, headers = device_login(system)
    base = "/api/v1/workflows"
    catalog = http.get(f"{base}/catalog", headers=headers, params={"schema_version": 2}).json()
    assert [item["version"] for item in catalog["items"]] == ["2.0.0"]
    released = http.get(f"{base}/ads-onboarding/2.0.0", headers=headers).json()
    assert released["graph"] == graph and released["digest"] == publication.json()["digest"]


def test_editor_upgrade_preserves_draft_and_adds_disabled_guide(editor_chromium):
    from playwright.sync_api import expect

    context, bridge = editor_chromium
    launcher = context.new_page()
    launcher.goto(f"chrome-extension://{bundle.EXTENSION_ID}/auto-magic.html")
    diagram = Path("deploy/automa/ads-before-ssn.automa.json").read_bytes()
    with context.expect_page() as opened:
        launcher.get_by_role("link", name="开户流程图", exact=False).click()
    guide = opened.value
    expect(guide.locator("nav .step")).to_have_count(6)
    guide.locator('a[href="#s06"]').click()
    expect(guide.locator('a[href="#s06"]')).to_have_attribute("aria-current", "true")
    with guide.expect_download() as download:
        guide.get_by_role("link", name="下载 Automa 画布").click()
    assert download.value.path().read_bytes() == diagram
    read_flows = "async () => Object.values((await chrome.storage.local.get('workflows')).workflows)"
    template = json.loads(Path("deploy/automa/extension/ads-onboarding.automa.json").read_bytes())
    template.update(id="auto-magic-ads-signup", name="已编辑的开户草稿")
    trigger = template["drawflow"]["nodes"][0]["data"]
    trigger.pop("adsSchema")
    template["drawflow"]["nodes"][-1]["data"]["intervalSeconds"] = 23
    launcher.evaluate(
        "workflow => chrome.storage.local.set({ workflows: { [workflow.id]: workflow } })", template
    )
    bridge.send("admin", environment="10001")
    trigger["adsSchema"] = 2
    flows = launcher.evaluate(read_flows)
    assert len(flows) == 2
    assert next(f for f in flows if f["id"] == template["id"]) == template
    chart = next(f for f in flows if f["id"] == "auto-magic-ads-before-ssn")
    assert chart["isDisabled"] is True and chart["drawflow"] == json.loads(diagram)["drawflow"]
    with pytest.raises(ValueError):
        normalize_graph(chart)
    chart["name"] = "编辑后的流程图"
    launcher.evaluate("flows => chrome.storage.local.set({workflows: flows})", flows)
    bridge.send("admin", environment="10001")
    assert launcher.evaluate(read_flows) == flows


def test_only_check_and_recheck_identity_before_action(chromium):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    bridge.send("start", mode="check", tab=tab)
    read = bridge.send("page", request={"action": "read", "mode": "check", "params": TARGET})
    assert read["stage"] == "business" and not read.get("error")
    for mode, expected in [("check", "read-only"), ("create", "identity-mismatch")]:
        if mode == "create":
            page.locator(".email").evaluate("el => el.textContent='different@example.test'")
        result = bridge.send(
            "page",
            documentId=read["documentId"],
            request={
                "action": "advance",
                "mode": mode,
                "expectedStage": "business",
                "params": {**TARGET, "website_url": "test.com"},
            },
        )
        assert result["error"] == expected
        assert page.locator("#website").input_value() == ""


def test_manual_sidebar_and_stale_success_in_isolated_browser(chromium, device):
    """Use a real cross-origin child frame backed exclusively by local routes."""
    context, bridge = chromium
    page, tab = prepared_tab(context)
    context.route(
        "https://ads.google.com/aw/policy/account",
        lambda route: route.fulfill(
            content_type="text/html", path=Path("tests/fixtures/ads-manual-policy.html")
        ),
    )
    context.route(
        "https://payments.google.com/**",
        lambda route: route.fulfill(
            content_type="text/html", body="<main>Simulated sidebar, no input fields</main>"
        ),
    )
    page.goto("https://ads.google.com/aw/policy/account")
    record = Checkpoint(device.root, device.profile.device_id, request(), "1.2.3", device.graph, False)
    record.state["tab"] = tab
    record.begin()
    now = [100.0]
    notices = []

    def progress(stage, message):
        if stage != "ads_verification":
            return
        notices.append(message)
        if "请本人" in message:
            assert page.evaluate("clicked") == 0
            page.evaluate("showPanel()")
            page.frame_locator("iframe").locator("main").wait_for()
        elif "侧栏" in message:
            assert record.snapshot.get("verification") != "verified"
            read = bridge.send("page", request={"mode": "check", "action": "read", "params": TARGET})
            assert read["manualFrame"] and read["verification"] == "required"
            assert "source=mock" not in str(read)
            assert bridge.send("refresh", documentId=read["documentId"], target=TARGET).get("error")
            page.evaluate("hidePanel()")
        elif "已回到原账号的验证页" in message:
            assert record.snapshot.get("verification") != "verified"
            page.evaluate("verified()")

    def tick(seconds):
        now[0] += seconds
        assert now[0] < 150, notices
        page.wait_for_timeout(5)

    status, _ = Flow(record, bridge, progress, lambda: False, clock=lambda: now[0], sleep=tick).run()
    assert status == "verified"
    assert all(
        any(part in line for line in notices) for part in ("请本人", "侧栏", "尚未读到", "连续两次")
    )
    assert not record.state.get("awaiting_person") and page.evaluate("clicked") == 0


def test_framed_payment_requires_bound_parent_and_single_grant(chromium):
    context, bridge = chromium
    frame_url = "https://payments.google.com/payments/test/form"
    context.route(
        frame_url,
        lambda route: route.fulfill(
            content_type="text/html",
            body="""
        <input aria-label="Card number"><input aria-label="MM/YY"><input aria-label="CVC">
        <button onclick="document.body.dataset.saved = 'yes'">Save</button>""",
        ),
    )
    page, tab = prepared_tab(context)
    page.evaluate(
        """url => {
      const frame = document.createElement('iframe')
      frame.src = url
      document.querySelector('main').replaceChildren(frame)
    }""",
        frame_url,
    )
    form = page.frame_locator("iframe")
    form.get_by_role("button", name="Save").wait_for()
    bridge.send("start", mode="resume", tab=tab)
    base = {
        "mode": "resume",
        "params": {
            **TARGET,
            "billing": {
                "card_number": "0000000000000000",
                "expiry": "12/35",
                "cvv": "000",
            },
        },
    }
    for _ in range(3):
        state = bridge.send("page", request={**base, "action": "read"})
        assert state.get("stage") == "payment" and not state.get("required"), state
        assert bridge.send(
            "page",
            paymentDocument=state["paymentDocument"],
            documentId=state["documentId"],
            request={**base, "action": "advance", "expectedStage": "payment"},
        )["changed"]
    state = bridge.send("page", request={**base, "action": "read"})
    assert state["required"] == "save_payment"
    args = dict(documentId=state["documentId"], paymentDocument=state["paymentDocument"])
    action = {**base, "action": "advance", "expectedStage": "payment"}
    assert bridge.send("page", **args, request=action)["error"] == "authorization-required"
    action.update(permit="save_payment", actionId="payment.card")
    page.locator(".email").evaluate("e => e.textContent = 'other@example.test'")
    assert bridge.send("page", **args, request=action)["error"] == "identity-mismatch"
    assert not form.locator("body").get_attribute("data-saved")
    page.locator(".email").evaluate("e => e.textContent = 'member@example.test'")
    assert bridge.send("page", **args, request=action)["changed"]
    assert form.locator("body").get_attribute("data-saved") == "yes"
    assert bridge.send("page", **args, request=action)["error"] == "already-submitted"


@pytest.mark.parametrize(
    ("task_email", "mailbox_email", "matches"),
    [
        (TARGET["email"], TARGET["email"], True),
        ("mem.ber@gmail.com", "member@gmail.com", True),
        ("mem.ber@example.test", "member@example.test", False),
        ("mem.ber@gmail.com", "another@gmail.com", False),
    ],
    ids=["exact", "gmail-dots", "workspace-dots", "wrong-mailbox"],
)
def test_signup_opens_google_sign_in_then_gmail_and_tracks_the_new_ads_tab(
    chromium, task_email, mailbox_email, matches
):
    context, bridge = chromium
    sign_in = "https://accounts.google.com/ServiceLogin"
    mailbox = "https://mail.google.com/mail/u/0/"
    google_args = {"service": "mail", "continue": "https://mail.google.com/mail/"}
    sign_in_requests = []

    def google_login(route):
        sign_in_requests.append(parse_qs(urlsplit(route.request.url).query))
        route.fulfill(content_type="text/html", body="<h1>Sign in to Gmail</h1>")

    context.route(re.compile(r"^https://accounts\.google\.com/ServiceLogin\?"), google_login)
    gmail = f"""<html lang="en-US"><body>
        <a aria-label="Google Account ({mailbox_email})" href="#">Profile</a>
        <button aria-label="Google apps" onclick="document.querySelector('iframe').hidden=false">Apps</button>
        <iframe hidden src="https://ogs.google.com/u/0/widget/app"></iframe></body></html>"""
    tile = '<a href="https://ads.google.com/aw/signup/aboutyourbusiness" target="_blank">Google Ads</a>'
    context.route(
        "https://mail.google.com/**", lambda r: r.fulfill(content_type="text/html", body=gmail)
    )
    context.route("https://ogs.google.com/**", lambda r: r.fulfill(content_type="text/html", body=tile))
    ads_page = SITE.replace(TARGET["email"], mailbox_email)
    context.route(
        "https://ads.google.com/**", lambda r: r.fulfill(content_type="text/html", body=ads_page)
    )
    host = context.pages[0]
    # Tabs started through chrome.tabs.create can skip Playwright routing for
    # their very first request. DNS is disabled, so direct these to the fixture.
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = dict(mode="create", email=task_email)
        opening = pool.submit(bridge.send, "start", **start)
        mail = None
        for _ in range(180):
            host.wait_for_timeout(100)
            for page in context.pages:
                if page.url.startswith(sign_in + "?"):
                    mail = page
                elif mail is None and page.url == "chrome-error://chromewebdata/":
                    mail = page
                    page.goto(f"{sign_in}?{urlencode(google_args)}")
            if opening.done():
                break
        assert opening.result()["loginTab"]
        assert mail and mail.url.startswith(sign_in + "?")
        mail.goto(mailbox)
        pages_before = len(context.pages)
        opening = pool.submit(bridge.send, "start", **start)
        for _ in range(180):
            host.wait_for_timeout(100)
            for page in context.pages:
                if page is not mail and page.url == "chrome-error://chromewebdata/":
                    page.goto("https://ads.google.com/aw/signup/aboutyourbusiness")
            if opening.done():
                break
        result = opening.result()
    assert len(sign_in_requests) == 1
    assert all(sign_in_requests[0].get(key) == [value] for key, value in google_args.items())
    if not matches:
        assert result["error"] == "identity-mismatch"
        assert [step["name"] for step in result["mailSteps"]] == ["gmail.entry", "gmail.language"]
        assert len(context.pages) == pages_before and mail.locator("iframe").is_hidden()
        return
    assert result.get("ok"), result
    host.wait_for_timeout(300)
    target = dict(TARGET, email=task_email)
    status = bridge.send("page", request={"action": "read", "mode": "check", "params": target})
    assert status["stage"] == "business"
    assert status["identity"] == target


def test_check_on_unaccepted_terms_only_reports_signup(chromium, device):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate("render('billing')")
    record = Checkpoint(
        device.root, device.profile.device_id, request("check"), "1.2.3", device.graph, False
    )
    record.state["tab"] = tab
    record.begin()
    status, _ = Flow(record, bridge, lambda *_: None, lambda: False).run()
    assert status == "completed" and "manual_terms" not in record.state
    assert not page.locator("main input").is_checked() and page.evaluate("steps.length") == 0


@pytest.mark.parametrize(
    "receipt", ["USD 1.00", "2.50 EUR", "USD 2.50", "USD 2.50</p><p>Amount paid: USD 1.00"]
)
def test_payment_checks_actual_receipt_before_dismissing(chromium, device, receipt):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate(
        """value => {
      history.replaceState({}, '', '/aw/policy/account');
      main.innerHTML='<h1>One-off payment</h1><p>Amount to pay: USD 2.50</p><button>Pay now</button>';
      main.onclick = () => {
        window.steps.push('pay');
        main.innerHTML='<h1>Payment successful</h1><p>Amount paid: '+value+'</p><button>Done</button>';
        main.onclick=()=>{window.steps.push('receipt');window.render('verified')};
      };
    }""",
        receipt,
    )
    record = Checkpoint(
        device.root, device.profile.device_id, request("resume", ["pay"]), "1.2.3", device.graph, False
    )
    record.state["tab"] = tab
    record.begin()

    def run():
        return Flow(record, bridge, lambda *_: None, lambda: False).run()

    if receipt == "USD 2.50":
        assert run()[0] == "verified"
        assert page.evaluate("steps") == ["pay", "receipt"]
    else:
        with pytest.raises(Unconfirmed, match="回执"):
            run()
        assert record.state["pending"] == "pay"
        with pytest.raises(Unconfirmed, match="回执"):
            run()
        assert page.evaluate("steps") == ["pay"]


def test_authorized_identity_drawer_rechecks_frame_and_account(chromium, device):
    context, bridge = chromium
    url = "https://payments.google.com/gp/w/u/0/identityverification?source=mock"
    context.route(
        "https://payments.google.com/**",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""<h2>Identity verification</h2>
        <input aria-label="Last 4 digits of your Social Security number">
        <button onclick="parent.postMessage(document.querySelector('input').value==='0000'?'done':'wrong','https://ads.google.com')">Submit</button>""",
        ),
    )
    page, tab = prepared_tab(context)
    page.evaluate(
        """src => {
      history.replaceState({}, '', '/aw/policy/account');
      main.innerHTML='<h1>Advertiser verification</h1><iframe src="'+src+'"></iframe>';
      window.addEventListener('message',e=>{
        if(e.data==='done'){window.steps.push('verified');render('verified')}
      });
    }""",
        url,
    )
    page.frame_locator("iframe").locator("input").wait_for()
    bridge.send("start", mode="resume", tab=tab, email=TARGET["email"])
    request_base = {"action": "read", "params": TARGET, "mode": "resume"}
    observation = bridge.send("page", request=request_base)
    assert observation["manualVerification"] and "identityDocument" not in observation
    state = bridge.send("page", request={**request_base, "allowIdentity": True})
    assert state["identityScope"] == "personal" and state["identityDocument"]
    command = dict(
        request={
            **request_base,
            "action": "advance",
            "expectedStage": "identity",
            "allowIdentity": True,
            "identityScope": "personal",
            "params": {**TARGET, "identity": {"ssn": "0000"}},
        },
        documentId=state["documentId"],
    )
    assert bridge.send("page", **command, identityDocument="stale")["error"] == "page-changed"
    page.locator(".email").evaluate("el=>el.textContent='other@example.test'")
    assert (
        bridge.send("page", **command, identityDocument=state["identityDocument"])["error"]
        == "identity-mismatch"
    )
    assert page.frame_locator("iframe").locator("input").input_value() == ""
    page.locator(".email").evaluate("(el,value)=>el.textContent=value", TARGET["email"])
    item = request("resume", ["submit_identity"], identity={"ssn": "0000"})
    record = Checkpoint(device.root, device.profile.device_id, item, "1.2.3", device.graph, False)
    record.state["tab"] = tab
    record.begin()
    assert Flow(record, bridge, lambda *_: None, lambda: False).run()[0] == "verified"
    assert record.state["used"] == ["identity.ssn"] and page.evaluate("steps") == ["verified"]


def test_verification_questions_share_a_document_but_not_answers(chromium, device):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate("""() => {
      history.replaceState({}, '', '/aw/policy/account');
      const questions = [
        ['Do you plan to run European Union political ads?', ['Yes','No'], 1],
        ["Do you manage Google Ads accounts for other organizations?", ['Yes','No'], 1],
        ["Who pays for your ads?", ['Sample User pays for their ads','Someone else'], 0],
      ];
      function show(i) {
        if(i===questions.length) return render('verified');
        const [question,answers,selected]=questions[i];
        main.innerHTML='<h2>'+question+'</h2>'+answers.map(a=>'<label><input name="a" type="radio">'+a+'</label>').join('')+'<button>Submit</button>';
        main.onclick=e=>{
          if(e.target.tagName!=='BUTTON')return;
          steps.push(main.querySelectorAll("input")[selected].checked);
          show(i+1);
        };
      }
      show(0);
    }""")
    item = request(
        "resume",
        ["submit_identity"],
        identity={
            "eu_political": False,
            "manages_others": False,
            "payer_self": True,
            "full_name": "Sample User",
            "ssn": "0000",
        },
    )
    record = Checkpoint(device.root, device.profile.device_id, item, "1.2.3", device.graph, False)
    record.state["tab"] = tab
    record.begin()
    supplied = []

    class Probe:
        def send(self, op, **payload):
            values = payload.get("request", {}).get("params", {}).get("identity")
            if values:
                supplied.append(set(values))
                assert "ssn" not in values
            return bridge.send(op, **payload)

    now = [0.0]
    result = Flow(
        record,
        Probe(),
        lambda *_: None,
        lambda: False,
        clock=lambda: now[0],
        sleep=lambda t: now.__setitem__(0, now[0] + t),
    ).run()
    assert result[0] == "verified" and page.evaluate("steps") == [True, True, True]
    assert record.state["used"] == ["identity.eu", "identity.organization", "identity.payer"]
    assert {"eu_political"} in supplied and {"payer_self", "full_name"} in supplied


def test_authorized_drawer_intro_then_personal_details(chromium, device):
    context, bridge = chromium
    url = "https://payments.google.com/gp/w/identityverification?source=mock"
    form = """<main><h2>What you'll need for verification</h2><button>Start verification</button></main>
    <script>
    const parentPage=document.querySelector('main');
    parentPage.querySelector('button').onclick=()=>{
      parentPage.innerHTML='<h2>Confirm your identity</h2><input aria-label="First name"><input aria-label="Last name">'
        +'<input aria-label="Date of birth"><input aria-label="Last 4 numbers"><button>Submit</button>';
      parentPage.querySelector('button').onclick=()=>{
        const values=Array.from(parentPage.querySelectorAll('input'),el=>el.value);
        if(values.join('/')==='Sample/User/01/02/1990/0000')parent.postMessage('done','https://ads.google.com')
      }
    };
    </script>"""
    context.route(
        "https://payments.google.com/**", lambda r: r.fulfill(content_type="text/html", body=form)
    )
    page, tab = prepared_tab(context)
    page.evaluate(
        """src => {
      history.replaceState({}, '', '/aw/policy/account');
      main.innerHTML='<h1>Advertiser verification</h1><iframe src="'+src+'"></iframe>';
      window.addEventListener("message",e=>{if(e.data==="done"){steps.push("verified");render('verified')}});
    }""",
        url,
    )
    page.frame_locator("iframe").get_by_text("Start verification").wait_for()
    item = request(
        "resume",
        ["submit_identity"],
        identity={
            "ssn": "0000",
            "full_name": "Sample User",
            "dob": "1990-01-02",
            "city": "not-needed-here",
        },
    )
    record = Checkpoint(device.root, device.profile.device_id, item, "1.2.3", device.graph, False)
    record.state["tab"] = tab
    record.begin()
    now = [0.0]

    def tick(t):
        now[0] += t
        page.wait_for_timeout(8)

    class Probe:
        def send(self, op, **payload):
            assert "not-needed-here" not in str(payload)
            return bridge.send(op, **payload)

    assert (
        Flow(record, Probe(), lambda *_: None, lambda: False, clock=lambda: now[0], sleep=tick).run()[0]
        == "verified"
    )
    assert record.state["used"] == ["identity.start", "identity.ssn"]
