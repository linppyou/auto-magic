"""Exercise the packaged extension and local executor with a synthetic Ads site."""

import json
import os
from contextlib import closing

import pytest

from client.ads_browser import Bridge
from client.ads_flow import Flow, Pause
from client.ads_state import Checkpoint
from client.workflows import bundle
from contracts.ads_catalog import normalize_graph
from test_ads import TARGET, device, request  # noqa: F401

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
            str(user_dir), channel="chromium", headless=True, viewport={"width": 1280, "height": 840},
            args=["--remote-debugging-port=0", "--host-resolver-rules=MAP * ~NOTFOUND",
                  f"--load-extension={extension}", f"--disable-extensions-except={extension}"],
        ) as context,
    ):
        port = int((user_dir / "DevToolsActivePort").read_text().splitlines()[0])
        context.route("https://ads.google.com/**", lambda route: route.fulfill(content_type="text/html", body=SITE))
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
        "create", ["settings", "save_payment", "submit_billing", "terms", "submit_identity"],
        website_url="test.com",
        billing={"name": "Sample User", "zip": "90210", "card_number": "0000000000000000",
                 "expiry": "12/35", "cvv": "000"},
        identity={"eu_political": False, "document_type": "passport",
                  "front": {"mimeType": "image/png",
                            "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFAwIAAOduhQAAAABJRU5ErkJggg=="}},
    )
    checkpoint = Checkpoint(device.root, device.profile.device_id, data, "1.2.3", device.graph, False)
    checkpoint.state["tab"] = tab
    checkpoint.begin()
    seen = set()
    flow = Flow(checkpoint, bridge, lambda step, msg: seen.add(step), lambda: False,
                sleep=lambda n: page.wait_for_timeout(min(n * 1000, 20)))
    status, _ = flow.run()
    assert status == "verified"
    assert seen == {"ads_target", "ads_business", "ads_settings", "ads_billing", "ads_verification", "ads_review"}
    assert page.evaluate("steps.length") == 14
    assert page.evaluate("steps.every(([key,ok])=>ok)")
    assert checkpoint.state["used"] == ["settings", "billing.profile", "payment.card", "terms", "billing.submit",
                                         "identity.eu", "identity.front", "identity.document"]
    assert not checkpoint.state.get("pending")


def test_editor_export_and_draft_parameters(chromium, device, tmp_path):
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
        result = bridge.send("page", documentId=read["documentId"], request={
            "action": "advance", "mode": mode, "expectedStage": "business",
            "params": {**TARGET, "website_url": "test.com"},
        })
        assert result["error"] == expected
        assert page.locator("main input").input_value() == ""
