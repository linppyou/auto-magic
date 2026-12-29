"""Stage-driven execution shared by approved releases and the local Automa editor."""

import json
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from .ads_inputs import ACTIONS
from .ads_state import Checkpoint
from .storage import ClientError
from .workflows.transport import Unconfirmed

MANUAL_WAIT_SECONDS = 15 * 60
MANUAL_POLL_SECONDS = 3
PAGE_WAIT_SECONDS = 45
# Independent cumulative deadline for an already pending write receipt. Page
# reloads, document changes and progress resets never extend this deadline.
RECEIPT_WAIT_SECONDS = 45
WORKSPACE_WAIT_SECONDS = 45
# Only explicit business steps after the terms gate can clear manual_terms.
# Returning to earlier/account pages never counts as the owner's confirmation.
TERMS_CONFIRMED_STAGES = frozenset({
    "billing", "created", "tag", "verification", "identity", "reviewing",
    "verified", "rejected", "supplement", "pay", "receipt",
})
PAYMENT_CONFIRMED_STAGES = frozenset({"receipt"})
PROGRESS_TRANSPORT_KEYS = frozenset({"documentId", "paymentDocument", "onPolicy", "identity", "language"})

STAGES = {
    "ads-target": {"workspace", "landing", "intro", "accounts"},
    "ads-business": {"business", "review", "link", "goal", "leave"},
    "ads-settings": {"settings"},
    "ads-billing": {"payment", "terms", "billing", "created"},
    "ads-verification": {"tag", "verification", "identity", "pay", "receipt"},
    "ads-review": {"reviewing", "verified", "rejected", "supplement"},
}
LABELS = {
    "ads-target": "核对目标账号",
    "ads-business": "核对业务资料和仅开户选项",
    "ads-settings": "核对美国、洛杉矶时区与美元",
    "ads-billing": "核对账单与开户状态",
    "ads-verification": "核对广告客户验证任务",
    "ads-review": "查询审核状态",
}
OUTCOMES = {
    "verified": "Google 已确认验证通过。",
    "rejected": "Google 显示验证未通过，请查看原账号。",
    "supplement": "Google 要求补充资料，请核对原账号。",
    "reviewing": "仍在审核中，已保留环境，可稍后继续查询。",
}
ERRORS = {
    "identity-missing": "页面未提供足够的账号信息，请核对登录身份及目标 CID。",
    "identity-mismatch": "当前账号与任务目标不符，已暂停。",
    "identity-ambiguous": "发现多个候选账号，请指定唯一的邮箱和 CID。",
    "sign-in": "请在原环境完成登录或安全验证后继续。",
    "gmail-entry": "未能确认指定邮箱的 Google 应用菜单或 Ads 入口。",
    "language-authorization": "需要切换为英文，当前任务尚未授权修改设置。",
    "language-unconfirmed": "无法核对英文界面设置，请检查原账号。",
    "missing-tab": "工作流标签页已关闭，请检查原环境。",
    "ambiguous-tab": "检测到多个 Ads 标签页，请核对本次任务。",
    "payment-frame": "付款控件位于独立框架，请在原页面完成操作后继续核对。",
    "amount-unconfirmed": "无法唯一确认应付金额与币种，已暂停。",
    "amount-changed": "付款金额已变化，已暂停。",
    "verification-manual": "验证页面缺少可唯一识别的任务，请核对待办。",
    "verification-ambiguous": "检测到多个验证任务或无法确认侧栏归属，请在原标签页核对。",
    "verification-unknown": "无法识别验证待办类型，请在原页面核对任务名称。",
    "control-disabled": "验证按钮尚不可用，请检查页面提示后再继续。",
    "parent-not-ready": "验证主页面尚未就绪，请检查当前标签页和扩展加载状态。",
    "unrecognized-origin": "已离开可识别的 Ads 页面，请核对原标签页。",
    "ambiguous-dialog": "页面存在多个弹窗，请核对当前验证窗口。",
    "unsupported-page": "当前地址不属于支持的开户或验证步骤，请核对原标签页。",
    "page-unavailable": "扩展未能读取当前页面，请核对原标签页和扩展版本。",
    "page-changed": "页面已切换，等待核对上次操作。",
    "manual": "请在原环境完成页面要求的人工操作。",
    "terms-manual": "页面条款需由本人亲自阅读并确认；系统不会自动勾选、点击或提交条款。请本人完成确认后从原任务继续。",
    "payment-manual": "付款必须由本人完成。系统仅提示、暂停并回读付款成功回执，不会自动付款或重复提交。",
    "field-required": "本步缺少必填资料，请在原页面核对。",
    "answer-required": "本步缺少与实际情况对应的选择，已暂停。",
    "signup-security": "页面要求安全验证，请本人在原浏览器完成后继续。",
    "signup-payment-declined": "Google 明确拒绝了付款方式，已停止自动操作，请核对原页面。",
    "signup-card-check": "付款方式需要本人核验，已停止操作，请在原窗口处理。",
    "signup-login-protection": "登录遇到账号保护提示，请本人检查账号状态后再继续。",
    "signup-blocker": "页面提示存在浏览器或扩展拦截，请检查原环境后再继续。",
    "signup-form-error": "开户表单有错误提示，请在原页面核对资料，系统不会重复提交。",
    "signup-link-ambiguous": "关联页面的操作不唯一，已停止，请核对原窗口。",
    "signup-review-incomplete": "业务资料核对页尚未就绪或内容不完整，请核对原页面。",
    "signup-choice-ambiguous": "开户页面存在多个候选选项，请核对后继续。",
    "stage-changed": "执行前页面步骤已发生变化，请核对原任务，系统不会重复点击。",
}
# Only fixed labels go into the encrypted checkpoint. Form values, URLs and
# visible page text are not navigation identities.
NAVIGATION_STAGES = {"intro", "link", "goal", "leave", "created", "tag", "receipt", "verification"}
NAVIGATION_KEYS = {"link": {"products", "linked", "more"}, "tag": {"later", "confirm", "warning"}}
KNOWN_STAGES = frozenset().union(*STAGES.values())
TRANSIENT_READ_ERRORS = frozenset({"identity-missing", "ambiguous-dialog", "page-unavailable", "parent-not-ready", "verification-unknown", "control-disabled"})
# A page may request one grant, never invent a new action key for a spent grant.
ACTIONS_BY_ID = {
    "settings": "settings",
    "terms": "terms",
    "payment.card": "save_payment",
    "billing.profile": "submit_billing",
    "billing.submit": "submit_billing",
    "pay": "pay",
    **{
        "identity." + part: "submit_identity"
        for part in ("front", "back", "document", "eu", "organization", "payer", "address", "ssn")
    },
}
READBACKS = {
    "settings": {"billing", "payment", "terms", "created"},
    "terms": {"billing", "payment", "created"},
    "billing.submit": {"created", "tag", "verification"},
    "pay": {"receipt"},
}
OBSERVATIONS = {
    "account": {"existing", "created", "signup"},
    "billing": {"saved", "required"},
    "verification": {"reviewing", "verified", "rejected", "supplement", "required"},
}


class Pause(ClientError):
    pass


def _page_progress(page: dict[str, Any]) -> str:
    """Fingerprint observable business state, excluding transport-only fields."""
    return json.dumps(
        {key: value for key, value in page.items() if key not in PROGRESS_TRANSPORT_KEYS},
        sort_keys=True, ensure_ascii=False, default=str,
    )


def _navigation(page: dict[str, Any]) -> str | None:
    """Distinguish a one-shot navigation from multiple field edits on the same page."""
    stage = page["stage"]
    if stage not in NAVIGATION_STAGES and not (
        stage in {"business", "review"} and page.get("navigation") is True
    ):
        return None
    key = page.get("navigationKey")
    if key is not None:
        if not isinstance(key, str) or key not in NAVIGATION_KEYS.get(stage, set()):
            raise Pause("无法识别当前导航子步骤，请在原页面核对。")
        return f"nav:{stage}:{key}"
    return f"nav:{stage}"


class Flow:
    def __init__(
        self,
        record: Checkpoint,
        bridge,
        progress: Callable,
        stop: Callable[[], bool],
        *,
        clock=time.time,
        sleep=time.sleep,
    ):
        self.record = record
        self.state = record.state
        self.bridge = bridge
        self.progress = progress
        self.stop = stop
        self.clock = clock
        self.sleep = sleep
        self.nodes = {n["label"]: n for n in record.graph["nodes"]}
        self.interval = self.nodes["ads-review"]["data"]["intervalSeconds"]
        self.visited_policy = False
        self.selected_account: str | None = None
        self.review_only = bool(self.state.get("review_until"))
        self.resume_check = bool(self.mode == "check" and self.state.get("tab"))
        self.refreshing_document = None
        self.bound = False
        self.last_stage = ""

    @property
    def mode(self):
        if self.review_only:
            return "check"
        return self.record.task.mode

    def _wait(self, seconds: float):
        end = self.clock() + max(seconds, 0)
        while self.clock() < end:
            if self.stop():
                raise Pause("已暂停，等待从原任务继续。")
            self.sleep(max(0, min(end - self.clock(), 0.5)))

    def _report(self, stage: str, message: str = ""):
        label = next((key for key, pages in STAGES.items() if stage in pages), "ads-target")
        node = self.nodes[label]
        self.record.stage = label.replace("-", "_")
        self.record.snapshot["node"] = node["id"]
        text = message or LABELS[label]
        self.record.save(text)
        self.progress(self.record.stage, text)

    def _params(self, stage=""):
        params = self.record.task.params
        result = {"email": params["email"], "cid": self.state.get("cid") or params["cid"]}
        if self.mode == "check":
            return result
        if stage == "business" and params.get("website_url"):
            result["website_url"] = params["website_url"]
        if stage == "settings":
            result.update({k: params[k] for k in ("country", "timezone", "currency")})
        if stage in ("payment", "billing"):
            card_fields = {"card_number", "expiry", "cvv"}
            result["billing"] = {
                key: value
                for key, value in params.get("billing", {}).items()
                if key == "name" or (key in card_fields) == (stage == "payment")
            }
        if stage == "identity":
            # Only the ordinary verification question answers are ever sent to
            # the page extension. Address, SSN, DOB, document type and document
            # images stay local and are never part of a page command payload.
            data = params.get("identity", {})
            allowed = {"eu_political", "manages_others", "payer_self", "full_name"}
            result["identity"] = {key: value for key, value in data.items() if key in allowed}
        return result

    def _read(self, stage: str = "") -> dict[str, Any]:
        watching = self.state.get("awaiting_person")
        return self.bridge.send(
            "page",
            request={
                "action": "read",
                "mode": "check" if watching else self.mode,
                "params": self._params("" if watching else stage),
            },
        )

    def _await_person(self, page: dict[str, Any]) -> dict[str, Any]:
        """Observe the same Ads tab only. A disappearing dialog isn't a verification result."""
        until = self.clock() + MANUAL_WAIT_SECONDS
        candidate: tuple[str, str] | None = None
        previous = ""
        next_update = 0.0
        if not self.state.get("awaiting_person"):
            self.state["awaiting_person"] = True
            self.record.snapshot["waiting_for_user"] = True
            # Persist the original tab before a stop request can interrupt the first poll.
            self._report("verification", "已保留原验证标签页，开始只读回查。")
        self.resume_check = False
        while not self.stop():
            if self.clock() >= until:
                raise Pause("等待本人验证超时，已保留原任务。请在原标签页核对后继续。")
            stage, error = page.get("stage"), page.get("error")
            if error and error not in TRANSIENT_READ_ERRORS:
                raise Pause(ERRORS.get(error, "验证页状态异常，请在原标签页核对。"))
            if stage in {"accounts", "workspace", "landing"}:
                raise Pause("已离开原验证页面，已停止自动回读。请在原标签页核对账号。")
            current = None
            if not error and stage not in {"loading", "unknown"}:
                # Don't expose the first, potentially transient, success in task history.
                self._verify({"identity": page.get("identity")})
                if not self.state.get("cid"):
                    raise Pause(ERRORS["identity-missing"])
                if (not page.get("manualVerification") and not page.get("manualFrame")
                        and page.get("onPolicy") and page.get("documentId")
                        and stage in OUTCOMES and page.get("verification") == stage
                        and not any(page.get(key) for key in ("required", "actionId", "needs"))):
                    current = (stage, page["documentId"])
            if current and candidate == current:
                if not self._acknowledge(page):
                    raise Unconfirmed("验证结果无法证明上一步提交成功，已保留原任务，请核对。")
                self.state.pop("awaiting_person")
                self.record.snapshot.pop("waiting_for_user", None)
                self._report("verification", "已连续两次核对原账号的验证结果，继续处理审核状态。")
                return page
            candidate = current
            if current:
                message = "已读到验证结果，正在复核原账号和页面状态。"
            elif page.get("manualFrame"):
                message = "等待本人在原标签页的验证侧栏完成操作。请保留页面，完成后自动回读。"
            elif page.get("manualVerification"):
                message = "请本人在原标签页完成验证。系统只读等待，无需反复点击继续。"
            elif error:
                message = ERRORS[error]
            elif stage in {"verification", "identity"}:
                message = "已回到原账号的验证页，尚未读到明确的审核结果。请检查是否仍有待办。"
            else:
                message = "尚未读到明确的验证结果。请保持原验证页打开，系统将自动复查。"
            self.record.snapshot["waiting_for_user"] = True
            if previous != message:
                self._report("verification", message)
                previous = message
                next_update = self.clock() + 30
            elif self.clock() >= next_update:
                self.progress("ads_verification", f"{message} 剩余等待 {int(until - self.clock())} 秒。")
                next_update = self.clock() + 30
            self._wait(min(MANUAL_POLL_SECONDS, until - self.clock()))
            page = self._read()
        raise Pause("人工验证回读已暂停，保留原任务和标签页。")

    def _verify(self, page: dict[str, Any], *, observe: bool = True) -> None:
        stage = page.get("stage")
        if stage in OUTCOMES and (
            page.get("verification") not in (None, stage)
            or any(page.get(k) for k in ("required", "actionId", "needs", "manualFrame", "manualVerification"))
        ):
            raise Pause("验证状态与页面待办不一致，请核对原任务。")
        if stage == "landing" and self.mode == "create":
            return
        observed = page.get("identity") or {}
        target = self._params()
        if not any(target.values()):
            raise Pause(ERRORS["identity-missing"])
        for key, value in target.items():
            if value and value != observed.get(key):
                raise Pause(ERRORS["identity-mismatch"])
        cid = observed.get("cid", "")
        if cid and (len(cid) != 10 or not cid.isascii() or not cid.isdigit()):
            raise Pause(ERRORS["identity-mismatch"])
        if cid and not self.state.get("cid"):
            self.state["cid"] = cid
            self.record.save("已绑定目标客户编号。")
        self.bound = True
        if not observe:
            return
        for field, allowed in OBSERVATIONS.items():
            if page.get(field) in allowed:
                if field == "account" and self.record.snapshot.get(field) == "created":
                    continue
                self.record.snapshot[field] = page[field]

    def _permit(self, page: dict) -> dict:
        grant, action = page.get("required"), page.get("actionId")
        if not grant:
            return {}
        if ACTIONS_BY_ID.get(action) != grant or not self.bound:
            raise Pause("当前控件无法匹配到预授权动作。")
        auth = self.record.task.authorization
        if grant not in auth["actions"]:
            raise Pause(f"本次任务未授权「{ACTIONS[grant]}」，请核对后继续。")
        if action in self.state.get("used", []):
            raise Unconfirmed("本次任务已执行过该动作，请核对原回执。")
        permission = {"permit": grant, "actionId": action}
        if grant == "pay":
            # Payment is always owner-operated, even for historical tasks that
            # still carry a pre-granted `pay` action. Never build/advance a new
            # payment permit; unknown historical payments stay read-only.
            raise Pause(ERRORS["payment-manual"])
        if page.get("acceptsTerms") and "terms" not in auth["actions"]:
            raise Pause("本次任务未授权接受条款。")
        if page.get("acceptsTerms"):
            permission["termsAllowed"] = True
        return permission

    def _acknowledge(self, page: dict[str, Any]) -> bool:
        """Only a positive readback can clear a persisted submission intent."""
        action = self.state.get("pending")
        if not action:
            return True
        stage = page["stage"]
        if action.startswith("nav:"):
            _, source, *key = action.split(":")
            if stage not in KNOWN_STAGES or stage in {"landing", "accounts"}:
                return False
            if stage == source:
                # The products/linked and tag/confirmation screens can share a
                # document and a stage. Neither a reload nor a spinner proves progress.
                if not key or not page.get("navigationKey") or _navigation(page) == action:
                    return False
            if source != "verification":
                self.state.setdefault("completed_navigation", []).append(action)
            acknowledged = True
        elif action == "payment.card":
            acknowledged = page.get("billing") == "saved" or stage == "created"
        elif action in READBACKS:
            acknowledged = stage in READBACKS[action]
        elif action == "billing.profile":
            acknowledged = stage in {"payment", "terms", "created"} or (
                stage == "billing" and page.get("actionId") == "billing.submit"
            )
        elif action in ACTIONS_BY_ID and action.startswith("identity."):
            acknowledged = stage in {"verification", "verified", "reviewing", "rejected", "supplement"}
            # Several verification forms share one URL and the same top-level
            # stage. Only advance when a distinct known subtask is present.
            next_id = page.get("actionId")
            if stage == "identity" and page.get("required") == "submit_identity":
                acknowledged = (
                    ACTIONS_BY_ID.get(next_id) == "submit_identity"
                    and next_id != action
                    and next_id not in self.state.get("used", [])
                )
        else:
            return False
        if not acknowledged:
            return False
        self.state.pop("pending")
        self.record.save("已核对上一步的页面结果。")
        return True

    def _advance(self, page: dict[str, Any]) -> bool:
        stage = page["stage"]
        if self.stop():
            raise Pause("已暂停，等待从原任务继续。")
        if self.mode == "check":
            raise Pause("状态查询已停止，未执行写入。")
        auth = self._permit(page)
        if auth:
            self.state["pending"] = auth["actionId"]
            self.state.setdefault("used", []).append(auth["actionId"])
            self.record.save("正在核对提交结果。")
        elif navigation := _navigation(page):
            if navigation in self.state.get("completed_navigation", []):
                raise Pause("页面已退回完成过的步骤，请核对原窗口，系统不会重复点击。")
            self.state["pending"] = navigation
            self.record.save("已记录导航步骤，等待原标签页切换。")
            if page.get("navigationKey"):
                auth["expectedNavigationKey"] = page["navigationKey"]
            if page.get("navigation"):
                auth["expectedNavigation"] = True
        result = self.bridge.send(
            "page",
            documentId=page["documentId"],
            paymentDocument=page.get("paymentDocument"),
            request={
                "action": "advance",
                "expectedStage": stage,
                "mode": self.mode,
                "params": self._params(stage),
                **auth,
            },
        )
        if result.get("error") or not result.get("changed"):
            if result.get("error") == "page-changed":
                # A navigation can destroy the listener before its reply arrives.
                # That is not proof of observable progress; the next read must
                # show a new stage/document before the retry budget resets.
                return False
            raise Pause(ERRORS.get(result.get("error"), "页面控件或授权已变化，请核对当前步骤。"))
        return True

    def _review(self, page):
        now = self.clock()
        self.record.snapshot["checked_at"] = datetime.fromtimestamp(now, UTC).isoformat()
        if self.mode == "check" and not self.review_only:
            return "reviewing", OUTCOMES["reviewing"]
        if not self.review_only:
            self.state["review_until"] = now + 300
            self.review_only = True
            self._minimize()
        remaining = self.state["review_until"] - now
        if remaining <= 0:
            return "reviewing", OUTCOMES["reviewing"]
        self._report("reviewing", f"已提交，等待审核。剩余约 {int(remaining)} 秒。")
        self._wait(min(self.interval, remaining))
        if self.clock() >= self.state["review_until"]:
            return "reviewing", OUTCOMES["reviewing"]
        self._refresh(page)
        return None

    def _refresh(self, page):
        result = self.bridge.send("refresh", documentId=page["documentId"], target=self._params())
        if result.get("error"):
            raise Unconfirmed("审核页已切换，请核实最新状态。")
        if result.get("reload"):
            self.refreshing_document = page["documentId"]
        self._wait(0.5)

    def _minimize(self):
        self.record.task = replace(
            self.record.task, params=self._params(), mode="check", authorization={"actions": []}
        )

    def _check_result(self, page):
        stage = page["stage"]
        self.record.snapshot["checked_at"] = datetime.fromtimestamp(self.clock(), UTC).isoformat()
        if stage in OUTCOMES:
            if stage == "reviewing":
                self._minimize()
            return stage, OUTCOMES[stage]
        if stage in {"verification", "identity"}:
            return "completed", "已核对账号，广告客户验证仍有待办。"
        if page.get("account") == "signup":
            return "completed", "当前账号尚在开户流程中。"
        return "unknown", "当前页面无法确认验证状态，请核对现场。"

    def run(self):
        if self.stop():
            raise Pause("已按照停止请求暂停执行。")
        params = self._params()
        pending = bool(
            self.state.get("pending") or self.state.get("awaiting_person")
            or self.state.get("manual_terms") or self.state.get("manual_payment")
        )
        tab = self.state.get("tab")
        if pending and (type(tab) is not int or tab <= 0):
            raise Unconfirmed("上次操作缺少原标签页，请保留现场核对。")
        if self.state.get("awaiting_person"):
            self._report("verification", "正在核对原验证标签页，恢复只读回查。")
        else:
            self._report("workspace")
        opened = self.bridge.send(
            "start",
            mode=self.mode,
            email=params["email"],
            tab=tab,
            requireExisting=pending,
            allowSettings="settings" in self.record.task.authorization["actions"],
        )
        if pending and (opened.get("error") or opened.get("tab") != tab):
            raise Unconfirmed("无法确认原标签页，已阻止重复提交。")
        if opened.get("error"):
            raise Pause(ERRORS.get(opened["error"], "打开 Ads 失败，请核对环境。"))
        if opened.get("tab"):
            self.state["tab"] = opened["tab"]
            self.record.save("已绑定 Ads 页面。")
        return self._loop()

    def _open_policy(self, page):
        if self.mode == "create" and not self.state.get("created"):
            raise Pause("已进入现有 Ads 工作区，首次开户任务已暂停。请核对账号或选择接续。")
        language = page.get("language", "").lower()
        change = self.mode != "check" and bool(language) and not language.startswith("en")
        if change and "settings" not in self.record.task.authorization["actions"]:
            raise Pause(ERRORS["language-authorization"])
        reply = self.bridge.send(
            "policy", documentId=page["documentId"], ensureEnglish=change, target=self._params()
        )
        if reply.get("error"):
            raise Pause(ERRORS.get(reply["error"], ERRORS["page-changed"]))
        self.visited_policy = True
        self.resume_check = False

    def _loop(self):
        deadline = self.clock() + PAGE_WAIT_SECONDS
        next_notice = self.clock() + 2
        attempts = 0
        actions = 0
        last_progress = None
        seen_progress = set()
        seen_stages = set()
        stage_actions = 0
        workspace_deadline = None
        receipt_action = None
        receipt_deadline = None
        while not self.stop():
            page = self._read()
            if self.stop():
                raise Pause("已暂停，未执行下一步操作。")
            if self.state.get("awaiting_person") or (page.get("manualVerification") and self.mode != "check"):
                page = self._await_person(page)
                deadline = self.clock() + PAGE_WAIT_SECONDS
            # A pending write receipt has one cumulative deadline that applies
            # to every ordinary wait branch below: loading/unknown, error,
            # accounts, workspace, reviewing and generic page waiting. Page
            # refreshes or stage timers can never extend it.
            pending_now = self.state.get("pending")
            if pending_now and not pending_now.startswith("nav:"):
                if pending_now != receipt_action:
                    receipt_action = pending_now
                    receipt_deadline = self.clock() + RECEIPT_WAIT_SECONDS
                if receipt_deadline is not None and self.clock() >= receipt_deadline:
                    raise Unconfirmed(
                        "上一步操作的回执在累计等待时限内未能确认，已保留原任务和提交意图，禁止重复提交。"
                    )
            else:
                receipt_action = None
                receipt_deadline = None
            stage, error = page.get("stage", "unknown"), page.get("error")
            if self.refreshing_document:
                if not page.get("documentId") or page["documentId"] == self.refreshing_document:
                    if self.clock() >= deadline:
                        raise Unconfirmed("审核状态页未重新加载，请核对当前环境。")
                    self._wait(0.5)
                    continue
                self.refreshing_document = None
            if error and error not in TRANSIENT_READ_ERRORS:
                raise Pause(ERRORS.get(error, "请核对当前页面和任务所需资料。"))
            if stage in {"loading", "unknown"} or error:
                detail = ERRORS.get(error or page.get("reason"), (
                    "验证页尚未显示明确的任务或审核状态。" if page.get("onPolicy")
                    else "页面正在加载。" if stage == "loading" else "当前页面未匹配到已知步骤。"
                ))
                effective_deadline = deadline
                if workspace_deadline is not None:
                    effective_deadline = min(effective_deadline, workspace_deadline)
                if self.clock() >= effective_deadline:
                    if workspace_deadline is not None and workspace_deadline <= deadline:
                        raise Pause("无法进入广告客户验证页。")
                    raise Pause(detail + " 等待超时，已暂停并保留原任务。")
                if self.clock() >= next_notice:
                    if page.get("onPolicy") and self.record.stage != "ads_verification":
                        self._report("verification", detail)
                    self.progress(self.record.stage, f"{detail} 还将重试约 {int(effective_deadline-self.clock())} 秒。")
                    next_notice = self.clock() + 10
                self._wait(0.5)
                continue
            # A recognised non-workspace business step is the only way out of
            # the workspace entry phase; loading/unknown kept its deadline.
            if workspace_deadline is not None and stage != "workspace":
                workspace_deadline = None
            manual_terms_continuation = False
            if self.state.get("manual_terms"):
                # Human terms confirmation is a gate, not a historic flag.
                # Only a recognised post-terms business step with explicit
                # evidence clears it; account/CID verification happens below
                # and only then may manual_terms actually be removed.
                if page.get("manualTerms") or stage == "terms":
                    raise Pause(ERRORS["terms-manual"])
                terms_completed = stage in TERMS_CONFIRMED_STAGES and (
                    stage != "billing" or page.get("termsAccepted") is True
                )
                if not terms_completed:
                    raise Pause("尚未读到条款确认后的明确业务结果，已保留人工确认标记和原现场，禁止自动返回或推进。")
                manual_terms_continuation = True
            if stage == "manual":
                raise Pause(ERRORS["manual"])
            if stage == "accounts":
                if self.state.get("pending"):
                    raise Unconfirmed("上次操作尚无明确回执，不能切换账号，请核对原页面。")
                if self.selected_account and self.selected_account == page.get("documentId"):
                    if self.clock() >= deadline:
                        raise Pause("账号选择尚未切换，请核对原标签页，系统不会再次点击。")
                    self._wait(0.5)
                    continue
                if (not self._params()["cid"] or self.mode == "create"
                        or self.selected_account or not page.get("documentId")):
                    raise Pause(ERRORS["identity-ambiguous"])
                self.selected_account = page["documentId"]
                result = self.bridge.send(
                    "page",
                    documentId=page["documentId"],
                    request={
                        "action": "select-account",
                        "mode": self.mode,
                        "params": self._params(),
                    },
                )
                if result.get("error") and result.get("error") != "page-changed":
                    raise Pause(ERRORS.get(result["error"], ERRORS["identity-ambiguous"]))
                self._wait(1)
                continue
            refresh = self.resume_check and page.get("onPolicy") and not page.get("manualVerification")
            self._verify(page, observe=not refresh and not (self.state.get("pending") and stage in OUTCOMES))
            if refresh:
                self.resume_check = False
                self._refresh(page)
                continue
            if self.state.get("pending", "").startswith("nav:") and not self._acknowledge(page):
                if self.clock() >= deadline:
                    raise Unconfirmed("上一导航步骤尚未确认切换，请核对原标签页，已阻止重复点击。")
                if self.clock() >= next_notice:
                    self.progress(self.record.stage, "正在等待原页面切换，不会重复点击。")
                    next_notice = self.clock() + 10
                self._wait(0.6)
                continue
            if stage != self.last_stage:
                self.last_stage = stage
                self._report(stage)
                if stage not in seen_stages:
                    seen_stages.add(stage)
                    stage_actions = 0
            progress = _page_progress(page)
            if last_progress is None:
                last_progress = progress
                seen_progress.add(progress)
            elif progress != last_progress:
                last_progress = progress
                # Two alternating states are a cycle, not sustained progress:
                # only a never-before-seen observed business state may refresh
                # the no-progress budget.
                if progress not in seen_progress:
                    seen_progress.add(progress)
                    attempts = 0
                    deadline = self.clock() + PAGE_WAIT_SECONDS
                    next_notice = self.clock() + 2
            if page.get("needs"):
                document = page.get("documentId")
                page = self._read(stage)
                if self.stop():
                    raise Pause("已暂停，未执行下一步操作。")
                if page.get("manualVerification"):
                    # Every read entry shares the same human verification
                    # readback: persist waiting, verify the same account/CID,
                    # require two stable identical outcomes on this document.
                    page = self._await_person(page)
                    deadline = self.clock() + PAGE_WAIT_SECONDS
                elif page.get("stage") != stage or page.get("documentId") != document:
                    raise Pause(ERRORS["page-changed"])
                self._verify(page)
                stage, error = page.get("stage", "unknown"), page.get("error")
            if page.get("error"):
                raise Pause(ERRORS.get(page["error"], "无法确认该步骤的表单或可用操作，已暂停。"))
            if page.get("needs"):
                raise Pause("缺少本步骤需要的任务资料，请补充后继续。")
            pending_now = self.state.get("pending")
            if pending_now and not pending_now.startswith("nav:"):
                if pending_now != receipt_action:
                    receipt_action = pending_now
                    receipt_deadline = self.clock() + RECEIPT_WAIT_SECONDS
            else:
                receipt_action = None
                receipt_deadline = None
            if pending_now and not self._acknowledge(page):
                if receipt_deadline is not None and self.clock() >= receipt_deadline:
                    raise Unconfirmed(
                        "上一步操作的回执在累计等待时限内未能确认，已保留原任务和提交意图，禁止重复提交。"
                    )
                if self.clock() >= deadline:
                    raise Unconfirmed("尚未确认上一步提交结果，已阻止重复提交。")
                self._wait(0.6)
                continue
            if not self.state.get("pending"):
                receipt_action = None
                receipt_deadline = None
            if manual_terms_continuation and self.state.get("manual_terms"):
                # Account/CID were validated by _verify above and the previous
                # receipt is acknowledged/absent. Only now is human terms
                # confirmation recorded as complete.
                self.state.pop("manual_terms", None)
                self.record.save("本人已确认条款，继续原任务。")
            if self.state.get("manual_payment"):
                if stage not in PAYMENT_CONFIRMED_STAGES:
                    raise Pause(ERRORS["payment-manual"])
                self.state.pop("manual_payment", None)
                self.record.save("已读到付款成功回执，继续后续流程。")
            if stage == "terms" or page.get("manualTerms"):
                # Terms confirmation is always a human boundary, including tasks
                # that still carry a historical pre-granted `terms` action.
                # This runs after the previous step's receipt was acknowledged.
                # Persist the original tab so resume cannot bind a replacement.
                self.state["manual_terms"] = True
                raise Pause(ERRORS["terms-manual"])
            if stage == "workspace":
                # Opening the policy/verification page has its own cumulative
                # budget. Workspace notification/avatar text changes must not
                # renew it.
                if workspace_deadline is None:
                    workspace_deadline = self.clock() + WORKSPACE_WAIT_SECONDS
                if self.clock() >= workspace_deadline:
                    raise Pause("无法进入广告客户验证页。")
                if not self.visited_policy:
                    self._open_policy(page)
                self._wait(0.6)
                continue
            if stage in OUTCOMES:
                self._verify(page)
                if stage == "reviewing":
                    result = self._review(page)
                    if not result:
                        deadline = min(self.state["review_until"], self.clock() + PAGE_WAIT_SECONDS)
                        continue
                    return result
                return self._check_result(page)
            if self.mode == "check":
                return self._check_result(page)
            if stage == "created":
                self.state["created"] = True
                self.record.save("已检测到 Google 账号创建回执。")
            if (stage == "pay" or page.get("required") == "pay" or page.get("actionId") == "pay") \
                    and not self.state.get("pending"):
                if "pay" in self.state.get("used", []):
                    raise Unconfirmed("本次任务已执行过付款动作，已阻止重复提交并核对原回执。")
                # Even legacy tasks carrying `pay` in authorization must not
                # dispatch a new payment from the executor.
                self.state["manual_payment"] = True
                raise Pause(ERRORS["payment-manual"])
            if attempts >= 50 or stage_actions >= 50 or actions >= 240 or self.clock() >= deadline:
                raise Pause("当前页面长时间未能完成，已暂停并保留原现场。")
            attempts += 1
            stage_actions += 1
            actions += 1
            self._advance(page)
            # A successful click reply is not proof of progress. The retry
            # budget is reset only by the next read's observed page/field
            # fingerprint change (progressKey included), never by _advance's
            # changed flag alone.
            pending_now = self.state.get("pending")
            if pending_now and not pending_now.startswith("nav:") and pending_now != receipt_action:
                receipt_action = pending_now
                receipt_deadline = self.clock() + RECEIPT_WAIT_SECONDS
            self._wait(0.6)
        raise Pause("已按照停止请求暂停执行。")
