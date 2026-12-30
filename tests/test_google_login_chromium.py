"""Run Google sign-in through the packaged extension on intercepted test pages."""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_ads import TARGET
from test_ads_signup_live import SITE, prepared_tab
from test_ads_signup_live import browser_session as browser_session
from test_ads_signup_live import chromium as chromium

from client.google_login import GoogleLoginBridge
from client.google_otp import authenticator_code
from client.hubstudio.api import GmailCredentials

pytestmark = pytest.mark.skipif(
    os.environ.get("AM_TEST_AUTOMA") != "1", reason="needs isolated Chromium and the packaged extension"
)

ADS = "https://ads.google.com/aw/signup/aboutyourbusiness"
SIGN_IN = "https://accounts.google.com/v3/signin/"
EMAIL = TARGET["email"]
PASSWORD = "fixture-only-password"
SEED = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
TIMESTAMP = 61


def test_password_page_checks_only_visible_account_evidence(chromium):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    assert bridge.send("start", mode="check", email=EMAIL, tab=tab) == {"ok": True, "tab": tab}
    url = SIGN_IN + "challenge/pwd"
    context.route(
        url,
        lambda route: route.fulfill(
            content_type="text/html",
            body=(
                '<main><div id="account"></div><input type="password" name="Passwd">'
                '<div id="passwordNext"><button>Next</button></div></main>'
            ),
        ),
    )
    page.goto(url)
    read = {"action": "read", "mode": "check", "params": TARGET}
    assert bridge.send("page", request=read)["loginTab"] == tab

    def chip(text, label):
        return (
            f'<div role="link" aria-label="Switch account, {label}">'
            f'<div jsname="bQIQze">{text}</div></div>'
        )

    def inspect(content):
        page.locator("#account").evaluate("(el, html) => { el.innerHTML = html; }", content)
        return bridge.send("login", action="read", tab=tab, email=EMAIL)

    other = "different@example.test"
    good = chip(EMAIL, EMAIL)
    assert inspect(good)["state"] == "password"
    assert inspect(f"<div hidden>{chip(other, other)}</div>" + good)["state"] == "password"
    for content, reason in [
        (f'<a href="/support">{EMAIL}</a>', "account-missing"),
        (f'<div aria-hidden="true">{good}</div>', "account-missing"),
        (chip(EMAIL, other), "account-mismatch"),
        (chip(other, other), "account-mismatch"),
        (good + chip(other, other), "account-ambiguous"),
        (good + f'<span id="profileIdentifier">{other}</span>', "account-ambiguous"),
    ]:
        assert inspect(content) == {"state": "manual", "step": "password", "reason": reason}
    assert page.locator("input").input_value() == ""


def _login_page(body, button, destination, *, field="", expected=""):
    return f"""<!doctype html><main>{body}</main><script>
    document.querySelector({json.dumps(button)}).onclick = () => {{
        const field = document.querySelector({json.dumps(field or "unused")});
        if (field && field.value !== {json.dumps(expected)}) {{
            field.setAttribute('aria-invalid', 'true');
            return;
        }}
        location.assign({json.dumps(destination)});
    }};
    </script>"""


@pytest.mark.parametrize("same_document", [False, True], ids=["navigation", "delayed-account"])
def test_packaged_google_authenticator_login_resumes_same_ads_tab(chromium, same_document):
    context, bridge = chromium
    page, tab = prepared_tab(context)
    page_count = len(context.pages)
    profile = f'<span id="profileIdentifier">{EMAIL}</span>'
    switcher = (
        f'<div role="link" aria-label="Switch account, {EMAIL}" tabindex="0">'
        f'<div jsname="bQIQze">{EMAIL}</div></div>'
    )
    identifier = SIGN_IN + "identifier"
    password = SIGN_IN + "challenge/pwd"
    selection = SIGN_IN + "challenge/selection"
    totp = SIGN_IN + "challenge/totp"
    pages = {
        identifier: _login_page(
            '<input id="identifierId" type="email"><button id="identifierNext">Next</button>',
            "#identifierNext",
            password,
            field="#identifierId",
            expected=EMAIL,
        ),
        password: _login_page(
            switcher + '<input type="password" name="Passwd"><button id="passwordNext">Next</button>',
            "#passwordNext",
            selection,
            field='input[name="Passwd"]',
            expected=PASSWORD,
        ),
        selection: _login_page(
            profile + "<button>Tap Yes on your phone</button>"
            '<button id="authenticator" data-challengetype="6">'
            "Get a verification code from the Google Authenticator app</button>",
            "#authenticator",
            totp,
        ),
        totp: _login_page(
            profile + '<input type="tel" id="totpPin"><button id="totpNext">Next</button>',
            "#totpNext",
            ADS,
            field="#totpPin",
            expected=authenticator_code(SEED, TIMESTAMP),
        ),
        ADS: SITE,
    }
    if same_document:
        password_fields = (
            '<input type="password" name="Passwd"><button id="passwordNext" disabled>Next</button>'
        )
        pages[identifier] = f"""<!doctype html><main>
          <input id="identifierId" type="email"><button id="identifierNext">Next</button>
          </main><script>
          document.querySelector('#identifierNext').onclick = () => {{
            if (document.querySelector('#identifierId').value !== {json.dumps(EMAIL)}) return;
            history.pushState(null, '', {json.dumps(password)});
            const main = document.querySelector('main');
            main.innerHTML = {json.dumps(password_fields)};
            window.revealAccount = () => main.insertAdjacentHTML('afterbegin', {json.dumps(switcher)});
            main.querySelector('#passwordNext').onclick = () => {{
              if (main.querySelector('[name=Passwd]').value !== {json.dumps(PASSWORD)}) return;
              location.assign({json.dumps(selection)});
            }};
          }};
          </script>"""
        del pages[password]
    visited = []
    unexpected = []

    def serve(route):
        if route.request.resource_type != "document":
            route.abort()
            return
        url = route.request.url
        if route.request.method != "GET" or url not in pages:
            unexpected.append(url)
            route.abort()
            return
        visited.append(url)
        route.fulfill(content_type="text/html", body=pages[url])

    context.route(re.compile(r"^https?://"), serve)
    reads = []
    submissions = []
    delayed_reasons = []

    def credentials():
        reads.append(True)
        return GmailCredentials(PASSWORD, SEED)

    with ThreadPoolExecutor(max_workers=1) as worker:

        def send(op, **data):
            if op == "login" and data["action"] == "submit":
                submissions.append((data["tab"], data["step"], data["documentId"]))
            # Keep Playwright pumping intercepted browser requests as CDP waits.
            result = worker.submit(bridge.send, op, **data)
            while not result.done():
                page.wait_for_timeout(10)
            reply = result.result()
            if same_document and op == "login" and data["action"] == "read":
                if reply.get("step") == "password" and reply.get("reason") == "account-missing":
                    delayed_reasons.append(reply["reason"])
                    page.evaluate("window.revealAccount()")
                elif reply.get("step") == "password" and reply.get("reason") == "control-disabled":
                    delayed_reasons.append(reply["reason"])
                    page.locator("#passwordNext").evaluate("(button) => { button.disabled = false; }")
            return reply

        login = GoogleLoginBridge(
            SimpleNamespace(send=send),
            EMAIL,
            credentials,
            lambda: True,
            lambda _: None,
            wall_clock=lambda: TIMESTAMP,
            sleep=lambda seconds: page.wait_for_timeout(seconds * 1000),
        )
        assert login.send("start", mode="check", email=EMAIL, tab=tab) == {"ok": True, "tab": tab}
        assert not reads
        page.goto(identifier)
        read = {"action": "read", "mode": "check", "params": TARGET}
        status = login.send("page", request=read)
        assert status.get("error") != "sign-in"
        page.wait_for_selector("main button")
        for _ in range(10):
            if status.get("stage") == "business":
                break
            page.wait_for_timeout(100)
            status = login.send("page", request=read)

    assert len(reads) == 1
    assert [step for _, step, _ in submissions] == ["identifier", "password", "authenticator", "totp"]
    assert {submitted_tab for submitted_tab, _, _ in submissions} == {tab}
    assert len({document for _, _, document in submissions}) == (3 if same_document else 4)
    assert delayed_reasons == (["account-missing", "control-disabled"] if same_document else [])
    assert visited == [identifier, *([] if same_document else [password]), selection, totp, ADS]
    assert not unexpected and page.url == ADS and len(context.pages) == page_count
    assert status["stage"] == "business" and status["identity"] == TARGET
