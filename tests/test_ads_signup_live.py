"""Exercise the packaged extension and local executor with a synthetic Ads site."""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from test_ads import TARGET, request
from test_ads import device as device

from client.ads_browser import Bridge
from client.ads_flow import Flow, Pause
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
<main></main>
<script>
const pages = {
  business: '<h1>Tell us about your business</h1><label>Website URL<input type="url"></label><button>Next</button>',
  review: '<section><h2>Describe what makes your business unique</h2><textarea>Delete</textarea></section>' +
    '<section><h2>What specific products or services are you advertising in this campaign?</h2>' +
    '<input value="delete"><material-chip>Product<button aria-label="Remove Product">×</button></material-chip></section>' +
    '<section><h2>Select web pages to get relevant image suggestions for your ads</h2>' +
    '<input type="checkbox" checked><input type="checkbox" checked></section>' +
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
    if (key==='business') ok=main.querySelector('input').value==='https://test.com/';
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
def chromium(tmp_path):
    from playwright.sync_api import sync_playwright

    extension = bundle.prepare(tmp_path)
    user_dir = tmp_path / "profile"
    with (
        sync_playwright() as pw,
        pw.chromium.launch_persistent_context(
            str(user_dir),
            channel="chromium",
            executable_path=os.environ.get("AM_TEST_CHROMIUM_EXE"),
            headless=True,
            viewport={"width": 1280, "height": 840},
            args=[
                "--remote-debugging-port=0",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                f"--load-extension={extension}",
                f"--disable-extensions-except={extension}",
            ],
        ) as context,
    ):
        port = int((user_dir / "DevToolsActivePort").read_text().splitlines()[0])
        context.route(re.compile(r"^https?://"), lambda route: route.abort())
        context.route(
            "https://ads.google.com/**", lambda route: route.fulfill(content_type="text/html", body=SITE)
        )
        with closing(Bridge(port, lambda: None)) as bridge:
            yield context, bridge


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


def test_complete_mock_signup_chromium(chromium, device):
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
    checkpoint = Checkpoint(device.root, device.profile.device_id, data, "1.2.3", device.graph, False)
    checkpoint.state["tab"] = tab
    checkpoint.begin()
    seen = set()
    manual = []
    now = [1000.0]

    def tick(seconds):
        now[0] += seconds
        page.wait_for_timeout(5)
        if checkpoint.state.get("awaiting_person") and not manual:
            assert page.locator('input[type=file]').evaluate("el => el.files.length") == 0
            manual.append("simulated human handoff")
            page.evaluate("render('verified')")

    def run():
        return Flow(
            checkpoint,
            bridge,
            lambda step, msg: seen.add(step),
            lambda: False,
            clock=lambda: now[0],
            sleep=tick,
        ).run()

    # Ads terms are a human boundary even though this historical task carries
    # the pre-granted `terms` action: pause, leave the checkbox untouched.
    with pytest.raises(Pause, match="条款"):
        run()
    assert not checkpoint.state.get("pending")
    assert checkpoint.state["used"] == ["settings", "billing.profile", "payment.card"]
    assert page.evaluate("document.querySelector('input[type=checkbox]').checked") is False
    assert all(key != "billing" for key, _ in page.evaluate("steps"))
    # The owner ticks the terms checkbox in the browser; the same task resumes
    # and continues without any automated terms action.
    page.evaluate("document.querySelector('input[type=checkbox]').click()")
    assert page.evaluate("document.querySelector('input[type=checkbox]').checked") is True
    status, _ = run()
    assert status == "verified"
    assert seen == {
        "ads_target",
        "ads_business",
        "ads_settings",
        "ads_billing",
        "ads_verification",
        "ads_review",
    }
    assert manual and page.evaluate("steps.length") == 13
    assert page.evaluate("steps.every(([key,ok])=>ok)")
    assert checkpoint.state["used"] == [
        "settings",
        "billing.profile",
        "payment.card",
        "billing.submit",
        "identity.eu",
    ]
    assert "terms" not in checkpoint.state["used"]
    assert not checkpoint.state.get("pending")


def test_editor_export_and_draft_parameters(chromium):
    from playwright.sync_api import expect

    context, bridge = chromium
    launcher = context.pages[0]
    response = bridge.send("admin", environment="10001")
    assert response["editor"]
    for _ in range(50):
        launcher.wait_for_timeout(100)
        editor = next((p for p in context.pages if "/newtab.html#" in p.url), None)
        if editor:
            break
    assert editor
    run = editor.locator('button[aria-label="执行"],button[aria-label="Execute"]')
    expect(editor.locator(".vue-flow__edge")).to_have_count(6)
    run.click()
    dialog = editor.locator("#am-ads-editor")
    expect(dialog).to_be_visible()
    dialog.locator("[name=email]").fill(TARGET["email"])
    dialog.locator("[name=interval]").fill("20")
    with editor.expect_download() as export:
        dialog.get_by_role("button", name="导出发布文件").click()
    data = export.value.path().read_text()
    assert TARGET["email"] not in data
    assert normalize_graph(json.loads(data))["nodes"][-1]["data"] == {"intervalSeconds": 20}
    dialog.get_by_role("button", name="在当前环境运行").click()
    editor.wait_for_timeout(200)
    task = bridge.send("take", editor=response["editor"])["job"]
    assert task["task"]["params"]["email"] == TARGET["email"]
    assert normalize_graph(task["graph"]) == normalize_graph(json.loads(data))
    assert bridge.send("notify", value={"done": True, "message": "已完成只读查询"})["connected"]
    expect(dialog.locator("[name=email]")).to_have_value("")
    expect(dialog.locator("[name=interval]")).to_have_value("15")
    stored = editor.evaluate("async () => JSON.stringify(await chrome.storage.local.get(null))")
    assert TARGET["email"] not in stored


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
        assert page.locator("main input").input_value() == ""


def test_manual_sidebar_and_stale_success_in_isolated_browser(chromium, device):
    """Use a real cross-origin child frame backed exclusively by local routes."""
    context, bridge = chromium
    page, tab = prepared_tab(context)
    context.route("https://ads.google.com/aw/policy/account", lambda route: route.fulfill(
        content_type="text/html", path=Path("tests/fixtures/ads-manual-policy.html")
    ))
    context.route("https://payments.google.com/**", lambda route: route.fulfill(
        content_type="text/html", body="<main>Simulated sidebar, no input fields</main>"
    ))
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
    assert all(any(part in line for line in notices) for part in ("请本人", "侧栏", "尚未读到", "连续两次"))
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
