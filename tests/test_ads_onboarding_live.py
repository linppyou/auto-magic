"""Exercise the built onboarding page script against a local Ads wizard fixture."""

import os
from zipfile import ZipFile

import pytest

from deploy.automa import package

FIXTURE = """
<!doctype html><html lang="en"><body><main></main><script>
const salesCard = `
  <marketing-objective-card-v2><selection-card>
    <div><span role="heading">Sales</span></div>
    <div><span role="heading">Sales</span></div>
  </selection-card></marketing-objective-card-v2>`;
const screens = {
  business: `
    <h1>Tell us about your business</h1>
    <div><material-radio role="radio" aria-checked="true">A website</material-radio>
    <input type="text"></div>
    <material-button class="next-button" role="button">Next</material-button>`,
  review: `
    <section><h2>Describe what makes your business unique</h2>
      <textarea>Suggested description</textarea></section>
    <section><h2>What specific products or services are you advertising in this campaign?</h2>
      <input placeholder="Products">
      <material-chip>First <button aria-label="Remove First">×</button></material-chip>
      <material-chip>Second <button aria-label="Remove Second">×</button></material-chip></section>
    <section><h2>Select web pages to get relevant image suggestions for your ads</h2>
      <label><input type="checkbox" checked>Website</label>
      <label><input type="checkbox" checked>Social page</label></section>
    <button>Next</button>`,
  link: `<h2>Link more accounts</h2><button>Skip</button><button>Next</button>`,
  goal: `<h2>Choose a goal</h2><button>Sales</button><a href="#account-only">Set up an account only</a>`,
  confirm: `
    <h1>Confirm your account settings</h1>
    <div><label>Billing country</label><select>
      <option>Canada</option><option>United States</option></select></div>
    <div><label>Time zone</label><select>
      <option>(GMT-05:00) New York Time</option><option>(GMT-08:00) Los Angeles Time</option></select></div>
    <div><label>Currency</label><select>
      <option>Canadian Dollar</option><option>US Dollar (USD $)</option></select></div>
    <button>Continue</button>`,
  other: `<h2>Choose your objective</h2><button>Next</button>`,
  objective: `
    <campaign-construction-selection>
      <h2>Choose your objective</h2>${salesCard}
      <marketing-objective-card-v2><selection-card>
        <div><span role="heading">Leads</span></div>
      </selection-card></marketing-objective-card-v2>
      <button disabled>Continue</button>
    </campaign-construction-selection>
    <button id="unrelated">Continue</button>`,
};
window.events = [];
window.render = name => {
  document.querySelector('main').innerHTML = screens[name];
  const main = document.querySelector('main');
  if (name === 'business') {
    main.querySelector('.next-button').onclick = () => {
      window.events.push(['website', main.querySelector('input').value]);
      render('review');
    };
  }
  if (name === 'review') {
    for (const button of main.querySelectorAll('material-chip button')) {
      button.onclick = () => button.closest('material-chip').remove();
    }
    [...main.querySelectorAll('button')].find(el => el.textContent === 'Next').onclick = () => {
      window.events.push(['review', main.querySelector('textarea').value,
        main.querySelectorAll('material-chip').length, main.querySelectorAll('input:checked').length]);
      render('link');
    };
  }
  if (name === 'link') {
    main.querySelector('button').onclick = () => {
      window.events.push(['skip']);
      render('goal');
    };
  }
  if (name === 'goal') {
    main.querySelector('a').onclick = event => {
      event.preventDefault();
      window.events.push(['account-only']);
      render('confirm');
    };
  }
  if (name === 'confirm' || name === 'other') main.querySelector('button').onclick = () => {
    window.events.push(['unexpected-submit']);
  };
  if (name === 'objective') {
    const wizard = main.querySelector('campaign-construction-selection');
    const [sales, leads] = wizard.querySelectorAll('selection-card');
    sales.onclick = () => {
      window.events.push(['sales']);
      for (const heading of sales.querySelectorAll('[role="heading"]')) {
        heading.parentElement.classList.add('selected');
      }
    };
    leads.onclick = () => window.events.push(['unexpected-leads']);
    main.querySelector('#unrelated').onclick = () => window.events.push(['unexpected-continue']);
    wizard.querySelector('button').onclick = () => {
      window.events.push(['sales-continue']);
      wizard.insertAdjacentHTML('beforeend', '<h2>Select a campaign type</h2><button>Search</button>');
      wizard.querySelectorAll('button')[1].onclick = () => window.events.push(['unexpected-type']);
    };
  }
};
render('business');
</script></body></html>
"""

MESSAGE_STUB = """
window.chrome ??= {};
window.chrome.runtime = {
  id: 'fixture',
  getURL: path => 'chrome-extension://fixture/' + path,
  onMessage: { addListener: fn => window.receiveOnboardingMessage = fn },
};
window.onboardingMessage = ({action, expectedStage, website, origin}) => {
  let reply = null;
  window.receiveOnboardingMessage({
    type: 'auto-magic:ads-business-onboarding', account: {ocid:'100'}, action, expectedStage, website,
  }, {id:'fixture', url:origin || 'chrome-extension://fixture/background.bundle.js'}, value=>reply=value);
  return reply;
};
"""


@pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1",
    reason="requires local Chrome for Testing and built extension",
)
def test_onboarding_cleans_only_screenshot_fields_and_stops_at_confirm(tmp_path):
    from playwright.sync_api import sync_playwright

    with ZipFile(package.OUTPUT / package.PACKAGE) as archive:
        script = tmp_path / "adsOnboarding.bundle.js"
        script.write_bytes(archive.read("adsOnboarding.bundle.js"))

    with sync_playwright() as pw, pw.chromium.launch(channel="chromium", headless=True) as browser:
        page = browser.new_page()
        page.add_init_script(MESSAGE_STUB)
        page.route(
            "https://ads.google.com/aw/campaigns?ocid=100",
            lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=FIXTURE),
        )
        page.goto("https://ads.google.com/aw/campaigns?ocid=100")
        page.add_script_tag(path=script)

        def message(action="read", stage=None, website=None, origin=None):
            return page.evaluate(
                "window.onboardingMessage",
                {
                    "action": action,
                    "expectedStage": stage,
                    "website": website,
                    "origin": origin,
                },
            )

        assert message() is None
        page.evaluate("history.pushState({}, '', '/aw/campaigns/new/business?ocid=100')")
        assert message() == {"stage": "business"}
        assert message("advance", "business", "test.com", "https://example.com/") is None
        assert message("advance", "business", "not a URL") == {"stage": "business", "done": False}
        assert page.evaluate("window.events") == []
        assert message("advance", "business", "test.com")["done"] is True
        for stage in ("review", "link", "goal", "confirm"):
            assert message()["stage"] == stage
            for _ in range(10):
                result = message("advance", stage)
                if result["done"]:
                    break
            else:
                pytest.fail(f"{stage} did not finish")
        assert page.evaluate("window.events") == [
            ["website", "https://test.com/"],
            ["review", "", 0, 0],
            ["skip"],
            ["account-only"],
        ]
        values = page.locator("select").evaluate_all(
            "controls => controls.map(control => control.selectedOptions[0].textContent)"
        )
        assert values == ["United States", "(GMT-08:00) Los Angeles Time", "US Dollar (USD $)"]
        assert page.get_by_role("button", name="Continue", exact=True).is_visible()
        page.evaluate("window.render('other')")
        assert message("advance", "review") == {"stage": "other", "done": False}
        assert "unexpected-submit" not in str(page.evaluate("window.events"))

        page.evaluate("""() => {
            window.events.length = 0;
            window.render('objective');
            const cards = document.querySelectorAll('marketing-objective-card-v2');
            cards[0].after(cards[0].cloneNode(true));
        }""")
        assert message() == {"stage": "objective"}
        assert message("advance", "objective") == {"stage": "objective", "done": False}
        assert page.evaluate("window.events") == []
        page.evaluate("document.querySelectorAll('marketing-objective-card-v2')[1].remove()")
        assert message("advance", "objective") == {"stage": "objective", "done": False}
        assert message("advance", "objective") == {"stage": "objective", "done": False}
        assert page.evaluate("window.events") == [["sales"]]
        page.evaluate(
            "document.querySelector('campaign-construction-selection button').disabled = false"
        )
        assert message("advance", "objective") == {"stage": "objective", "done": True}
        assert message() == {"stage": "campaign-type"}
        assert message("advance", "objective") == {"stage": "campaign-type", "done": False}
        assert page.evaluate("window.events") == [["sales"], ["sales-continue"]]
