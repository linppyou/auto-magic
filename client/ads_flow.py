"""Stage-driven execution shared by approved releases and the local Automa editor."""

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

from contracts.ads_catalog import ADS_CONTROLS, EDITABLE_SCHEMA

from .ads_inputs import ACTIONS
from .ads_state import Checkpoint
from .storage import ClientError
from .workflows.transport import Unconfirmed

STAGES = {
    "ads-target": {"workspace", "landing", "intro", "accounts"},
    "ads-business": {"business", "review", "link", "goal", "leave"},
    "ads-settings": {"settings"},
    "ads-billing": {"payment", "terms", "billing", "created"},
    "ads-verification": {"tag", "verification", "identity", "pay", "receipt"},
    "ads-review": {"reviewing", "verified", "rejected", "supplement"},
}
STAGE_LABEL = {stage: label for label, stages in STAGES.items() for stage in stages}
STAGE_ORDER = {label: index for index, label in enumerate(STAGES)}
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
    "page-changed": "页面已切换，等待核对上次操作。",
    "manual": "请在原环境完成页面要求的人工操作。",
    "field-required": "本步缺少必填资料，请在原页面核对。",
    "answer-required": "本步缺少与实际情况对应的选择，已暂停。",
}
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
    "billing.submit": {"created", "tag", "workspace", "verification"},
    "pay": {"receipt"},
}
OBSERVATIONS = {
    "account": {"existing", "created", "signup"},
    "billing": {"saved", "required"},
    "verification": {"reviewing", "verified", "rejected", "supplement", "required"},
}
GRAPH_COMPLETE = "completed", "已完成画布中的节点。"


class Pause(ClientError):
    pass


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
        self.steps = (
            record.graph["nodes"][1:] if record.graph.get("schemaVersion") == EDITABLE_SCHEMA else None
        )
        self.interval = self.nodes.get("ads-review", {}).get("data", {}).get("intervalSeconds", 15)
        if self.steps is not None:
            order = [STAGE_ORDER[node["label"]] for node in self.steps if node["label"] in STAGE_ORDER]
            self.default_order = order == sorted(order)
        self.visited_policy = False
        self.selected_account = False
        self.review_only = bool(self.state.get("review_until"))
        self.resume_check = bool(self.mode == "check" and self.state.get("tab"))
        self.refreshing_document = None
        self.bound = False
        self.last_stage = ""
        self.last_node = ""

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

    def _report(self, stage: str, message: str = "", *, node=None):
        label = STAGE_LABEL.get(stage, "ads-target")
        node = node or self.nodes.get(label)
        self.record.stage = label.replace("-", "_")
        if node:
            self.record.snapshot["node"] = node["id"]
        else:
            self.record.snapshot.pop("node", None)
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
            result["identity"] = params.get("identity", {})
        return result

    def _instructions(self, node):
        if not node:
            return {}
        if node["label"] == "ads-action":
            data = node["data"]
            result = {"operation": data}
            if data["control"] == "business.next":
                label = next(
                    (
                        previous["data"]["label"]
                        for previous in reversed(self.steps[: self._graph_position()])
                        if previous["label"] == "ads-action"
                        and previous["data"]["control"] == "business.website"
                    ),
                    "",
                )
                if label:
                    result["selectors"] = {"business.website": label}
            return result
        return {"selectors": node["data"]["actions"]} if node["data"].get("actions") else {}

    def _read(self, stage="", *, node=None, probe=False, page=None):
        binding = {}
        if page is not None:
            if not page.get("documentId"):
                raise Unconfirmed("无法绑定当前画布节点的页面。")
            binding["documentId"] = page["documentId"]
            if page.get("paymentDocument"):
                binding["paymentDocument"] = page["paymentDocument"]
        return self.bridge.send(
            "page",
            **binding,
            request={
                "action": "read",
                "mode": self.mode,
                "params": self._params(stage),
                **({"probeOnly": True} if probe else self._instructions(node)),
            },
        )

    def _verify(self, page):
        stage = page.get("stage")
        if stage == "landing" and self.mode == "create":
            return
        observed = page.get("identity") or {}
        target = self._params()
        if not any(target.values()):
            raise Pause(ERRORS["identity-missing"])
        def gmail_value(raw):
            text = str(raw or "").strip().lower()
            local, sep, domain = text.partition("@")
            return local.replace(".", "") + "@gmail.com" if sep and domain in {"gmail.com", "googlemail.com"} else text
        for key, value in target.items():
            same = gmail_value(value) == gmail_value(observed.get(key)) if key == "email" else value == observed.get(key)
            if value and not same:
                raise Pause(ERRORS["identity-mismatch"])
        cid = observed.get("cid", "")
        if cid and (len(cid) != 10 or not cid.isascii() or not cid.isdigit()):
            raise Pause(ERRORS["identity-mismatch"])
        if cid and not self.state.get("cid"):
            self.state["cid"] = cid
            self.record.save("已绑定目标客户编号。")
        self.bound = True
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
            if page.get("amount") != auth["amount"] or page.get("currency") != auth["currency"]:
                raise Pause("应付金额或币种与本次授权不匹配。")
            permission.update(amount=auth["amount"], currency=auth["currency"])
        if page.get("acceptsTerms") and "terms" not in auth["actions"]:
            raise Pause("本次任务未授权接受条款。")
        if page.get("acceptsTerms"):
            permission["termsAllowed"] = True
        return permission

    def _acknowledge(self, page):
        """Only a positive readback can clear a persisted submission intent."""
        action = self.state.get("pending")
        if not action:
            return True
        stage = page["stage"]
        if action == "payment.card":
            acknowledged = page.get("billing") == "saved" or stage == "created"
        elif action in READBACKS:
            acknowledged = stage in READBACKS[action]
        elif action == "billing.profile":
            acknowledged = stage in {"payment", "terms", "created"} or (
                stage == "billing" and page.get("actionId") != action and not page.get("error")
            )
        else:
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
        if not acknowledged:
            return False
        self.state.pop("pending")
        self.record.save("已核对上一步的页面结果。")
        return True

    def _advance(self, page, *, node=None):
        stage = page["stage"]
        if self.stop():
            raise Pause("已暂停，等待从原任务继续。")
        if self.mode == "check":
            raise Pause("状态查询已停止，未执行写入。")
        auth = self._permit(page)
        explicit = node and node["label"] == "ads-action"
        if explicit:
            if auth:
                raise Pause("该画布操作无法使用任务预授权。")
            self.state["graph_pending"] = node["id"]
            self.record.save("已登记画布操作，等待页面确认。")
        if auth:
            self.state["pending"] = auth["actionId"]
            self.state.setdefault("used", []).append(auth["actionId"])
            self.record.save("正在核对提交结果。")
        result = self.bridge.send(
            "page",
            documentId=page["documentId"],
            paymentDocument=page.get("paymentDocument"),
            request={
                "action": "advance",
                "expectedStage": stage,
                "mode": self.mode,
                "params": self._params(stage),
                **self._instructions(node),
                **auth,
            },
        )
        changed = result.get("changed")
        if result.get("error") or not changed or (explicit and changed is not True):
            if explicit:
                raise Unconfirmed("画布操作尚无明确结果，已阻止重复执行。")
            if result.get("error") == "page-changed":
                # A navigation can destroy the listener before its reply arrives.
                return
            raise Pause(ERRORS.get(result.get("error"), "页面控件或授权已变化，请核对当前步骤。"))

    def _graph_position(self):
        cursor = self.state.get("graph_cursor", 0)
        if type(cursor) is not int or not 0 <= cursor <= len(self.steps):
            raise Unconfirmed("无法核对工作流节点进度。")
        return cursor

    @staticmethod
    def _matches(node, stage):
        if node["label"] == "ads-action":
            return ADS_CONTROLS[node["data"]["control"]]["stage"] == stage
        return stage in STAGES[node["label"]]

    def _select_node(self, stage):
        position = self._graph_position()
        if position == len(self.steps):
            return None
        node = self.steps[position]
        if self._matches(node, stage):
            return node
        current_order = STAGE_ORDER.get(STAGE_LABEL.get(stage), -1)
        if self.state.get("graph_entered"):
            position += 1
            if position == len(self.steps) and current_order > STAGE_ORDER[node["label"]]:
                self._complete_node(position)
                return None
        # Google can legitimately omit an earlier default section, for example
        # when resuming from policy. An explicit control or reordered section
        # must never be skipped based only on the currently visible page.
        for index in range(position, len(self.steps)):
            node = self.steps[index]
            if self._matches(node, stage):
                self._complete_node(index)
                return node
            order = STAGE_ORDER.get(node["label"])
            if (
                not self.default_order
                or order is None
                or order >= current_order
                or node["data"].get("actions")
            ):
                break
        raise Pause("当前页面与画布的执行顺序不匹配，请核对节点和原页面。")

    def _complete_node(self, position):
        self.state["graph_cursor"] = position
        self.state.pop("graph_entered", None)
        self.state.pop("graph_pending", None)
        self.record.save("已确认画布节点进度。")
        return position == len(self.steps)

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
        if (
            self.steps is not None
            and self._graph_position() == len(self.steps)
            and not self.state.get("graph_pending")
            and not self.state.get("pending")
        ):
            return GRAPH_COMPLETE
        params = self._params()
        self._report("workspace")
        opened = self.bridge.send(
            "start",
            mode=self.mode,
            email=params["email"],
            tab=self.state.get("tab"),
            allowSettings="settings" in self.record.task.authorization["actions"],
        )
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
        editable = self.steps is not None
        deadline = self.clock() + 45
        attempts = 0
        actions = 0
        while not self.stop():
            page = self._read(probe=editable)
            stage, error = page.get("stage", "unknown"), page.get("error")
            if self.refreshing_document:
                if not page.get("documentId") or page["documentId"] == self.refreshing_document:
                    if self.clock() >= deadline:
                        raise Unconfirmed("审核状态页未重新加载，请核对当前环境。")
                    self._wait(0.5)
                    continue
                self.refreshing_document = None
            if error and error not in {"identity-missing", "ambiguous-dialog"}:
                raise Pause(ERRORS.get(error, "请核对当前页面和任务所需资料。"))
            if stage in {"loading", "unknown"} or error:
                if self.clock() >= deadline:
                    raise Pause(ERRORS.get(error, "等待页面可识别超时，请核对登录或当前步骤。"))
                self._wait(0.5)
                continue
            if stage == "manual":
                raise Pause(ERRORS["manual"])
            if stage == "accounts":
                if editable and (self.state.get("pending") or self.state.get("graph_pending")):
                    raise Unconfirmed("上一步操作尚无明确结果，请核对原页面。")
                if not self._params()["cid"] or self.mode == "create" or self.selected_account:
                    raise Pause(ERRORS["identity-ambiguous"])
                self.selected_account = True
                self.bridge.send(
                    "page",
                    documentId=page["documentId"],
                    request={
                        "action": "select-account",
                        "mode": self.mode,
                        "params": self._params(),
                    },
                )
                self._wait(1)
                continue
            self._verify(page)
            if self.resume_check and page.get("onPolicy"):
                self.resume_check = False
                self._refresh(page)
                continue
            node = None
            if editable:
                position = self._graph_position()
                active = self.steps[position] if position < len(self.steps) else None
                matches = active is not None and self._matches(active, stage)
                if intent := self.state.get("graph_pending"):
                    if not matches or active["id"] != intent or self.mode == "check":
                        raise Unconfirmed("画布操作尚无明确结果，已阻止重复执行。")
                if self.state.get("pending") and not matches and not self._acknowledge(page):
                    if self.clock() >= deadline:
                        raise Unconfirmed("尚未确认上一步提交结果，已阻止重复提交。")
                    self._wait(0.6)
                    continue
                if (
                    stage == "workspace"
                    and self.mode != "check"
                    and matches
                    and position + 1 == len(self.steps)
                    and not self.state.get("pending")
                    and (self.state.get("graph_entered") or not active["data"].get("actions"))
                ):
                    self._report(stage, node=active)
                    self._complete_node(position + 1)
                    return GRAPH_COMPLETE
                if stage != "workspace" and (self.mode != "check" or self.review_only):
                    node = self._select_node(stage)
                    if node is None:
                        return GRAPH_COMPLETE
                    if stage not in OUTCOMES:
                        observed = page
                        page = self._read(node=node, page=observed)
                        if not self._same_page(observed, page):
                            if self.clock() >= deadline:
                                raise Pause("无法确认当前画布节点的页面，请核对原环境。")
                            self._wait(0.5)
                            continue
                        self._verify(page)
                        if node["label"] != "ads-action":
                            self.state["graph_entered"] = True
            node_id = node["id"] if node else ""
            if stage != self.last_stage or node_id != self.last_node:
                self.last_stage = stage
                self.last_node = node_id
                self._report(stage, node=node)
                attempts = 0
                deadline = self.clock() + 45
            if page.get("needs"):
                observed = page
                page = self._read(stage, node=node, page=observed if editable else None)
                if editable and not self._same_page(observed, page):
                    if self.clock() >= deadline:
                        raise Pause("无法确认当前画布节点的页面，请核对原环境。")
                    self._wait(0.5)
                    continue
                if page.get("stage") != stage:
                    continue
                self._verify(page)
            if self.state.get("pending") and not self._acknowledge(page):
                if self.clock() >= deadline:
                    raise Unconfirmed("尚未确认上一步提交结果，已阻止重复提交。")
                self._wait(0.6)
                continue
            if stage == "workspace":
                if not self.visited_policy:
                    self._open_policy(page)
                    deadline = self.clock() + 45
                elif self.clock() >= deadline:
                    raise Pause("无法进入广告客户验证页。")
                self._wait(0.6)
                continue
            if stage in OUTCOMES:
                if node and self._graph_position() + 1 < len(self.steps):
                    raise Pause("审核结果已出现，画布后续节点无法在当前页面执行。")
                if stage == "reviewing":
                    result = self._review(page)
                    if not result:
                        deadline = min(self.state["review_until"], self.clock() + 45)
                        continue
                    return result
                return self._check_result(page)
            if self.mode == "check":
                return self._check_result(page)
            explicit = node is not None and node["label"] == "ads-action"
            if explicit and page.get("operationDone") is True and not page.get("error"):
                if ADS_CONTROLS[node["data"]["control"]]["kind"] not in {"fill", "clear"}:
                    raise Unconfirmed("无法确认画布点击操作的结果。")
                if self._complete_node(self._graph_position() + 1):
                    return GRAPH_COMPLETE
                continue
            if self.state.get("graph_pending"):
                raise Unconfirmed("画布操作尚无明确结果，已阻止重复执行。")
            if stage == "created":
                self.state["created"] = True
                if node and self._graph_position() + 1 == len(self.steps):
                    self._complete_node(len(self.steps))
                    return GRAPH_COMPLETE
                self.record.save("已检测到 Google 账号创建回执。")
            if page.get("needs"):
                raise Pause("缺少本步骤需要的任务资料，请补充后继续。")
            if page.get("error"):
                raise Pause(ERRORS.get(page["error"], "无法确认该步骤的表单或可用操作，已暂停。"))
            if attempts >= 50 or actions >= 240 or self.clock() >= deadline:
                raise Pause("当前页面长时间未能完成，已暂停并保留原现场。")
            attempts += 1
            actions += 1
            self._advance(page, node=node)
            if explicit and self._complete_node(self._graph_position() + 1):
                return GRAPH_COMPLETE
            self._wait(0.6)
        raise Pause("已按照停止请求暂停执行。")

    @staticmethod
    def _same_page(first, second):
        return (
            second.get("error") != "page-changed"
            and first.get("stage") == second.get("stage")
            and first.get("documentId") == second.get("documentId")
            and first.get("paymentDocument") == second.get("paymentDocument")
        )
