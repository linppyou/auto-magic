"""Exercise the packaged extension and local executor with a synthetic Ads site."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from test_ads import TARGET, request
from test_ads import device as device
from test_server import device_login, login
from test_server import system as system

from client.ads_browser import Bridge, _browser_endpoint
from client.ads_flow import Flow
from client.ads_state import Checkpoint
from client.workflows import bundle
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


def test_editable_standalone_fill_then_click_changes_real_controls(chromium, device):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page.evaluate("""() => {
        document.querySelector('main h1').textContent = 'Tell us about your business';
        const website = document.querySelector('#website');
        website.parentElement.firstChild.textContent = 'Campaign destination';
        const next = document.querySelector('main button');
        next.onclick = () => { window.chosenButton = 'Next'; };
        const alternate = next.cloneNode(true);
        alternate.textContent = 'Continue';
        alternate.onclick = () => { window.chosenButton = 'Continue'; };
        next.after(alternate);
    }""")
    nodes = [
        {"id": "manual", "label": "trigger", "data": {"type": "manual"}},
        {
            "id": "fill-site",
            "label": "ads-action",
            "data": {"control": "business.website", "label": "Campaign destination"},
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
    seen = set()
    now = [1000.0]

    def tick(seconds):
        now[0] += seconds
        page.wait_for_timeout(5)

    flow = Flow(
        checkpoint,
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
    assert checkpoint.state["used"] == [
        "settings",
        "billing.profile",
        "payment.card",
        "terms",
        "billing.submit",
        "identity.eu",
        "identity.front",
        "identity.document",
    ]
    assert not checkpoint.state.get("pending")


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


def test_signup_starts_in_gmail_and_tracks_the_new_ads_tab(chromium):
    context, bridge = chromium
    gmail = """<html lang="en-US"><body>
        <a aria-label="Google Account (member@example.test)" href="#">Profile</a>
        <button aria-label="Google apps" onclick="document.querySelector('iframe').hidden=false">Apps</button>
        <iframe hidden src="https://ogs.google.com/u/0/widget/app"></iframe></body></html>"""
    tile = '<a href="https://ads.google.com/aw/signup/aboutyourbusiness" target="_blank">Google Ads</a>'
    context.route(
        "https://mail.google.com/**", lambda r: r.fulfill(content_type="text/html", body=gmail)
    )
    context.route("https://ogs.google.com/**", lambda r: r.fulfill(content_type="text/html", body=tile))
    host = context.pages[0]
    # Tabs started through chrome.tabs.create can skip Playwright routing for
    # their very first request. DNS is disabled, so direct these to the fixture.
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(bridge.send, "start", mode="create", email=TARGET["email"])
        mail = None
        for _ in range(180):
            host.wait_for_timeout(100)
            for page in context.pages:
                if page.url == "chrome-error://chromewebdata/":
                    if mail is None:
                        mail = page
                        page.goto("https://mail.google.com/mail/u/0/")
                    elif page is not mail:
                        page.goto("https://ads.google.com/aw/signup/aboutyourbusiness")
                elif page.url.startswith("https://mail.google.com/") and mail is None:
                    mail = page
                    page.goto("https://mail.google.com/mail/u/0/")
            if opening.done():
                break
        assert opening.result().get("ok")
    host.wait_for_timeout(300)
    status = bridge.send("page", request={"action": "read", "mode": "check", "params": TARGET})
    assert status["stage"] == "business"
    assert status["identity"] == TARGET
