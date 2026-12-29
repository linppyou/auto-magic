"""Portable, data-free Google Ads workflow definition for the server and executor."""

import hashlib
import json
import re

WORKFLOW_ID = "ads-onboarding"
NODE_LABELS = (
    "trigger",
    "ads-target",
    "ads-business",
    "ads-settings",
    "ads-billing",
    "ads-verification",
    "ads-review",
)
EDITABLE_SCHEMA = 2
ADS_CONTROLS = {
    "intro.start": {"node": "ads-target", "stage": "intro", "kind": "click", "standalone": True},
    "business.website": {
        "node": "ads-business",
        "stage": "business",
        "kind": "fill",
        "standalone": True,
    },
    "business.next": {"node": "ads-business", "stage": "business", "kind": "click", "standalone": True},
    "review.description": {
        "node": "ads-business",
        "stage": "review",
        "kind": "clear",
        "standalone": True,
    },
    "review.product": {"node": "ads-business", "stage": "review", "kind": "clear", "standalone": True},
    "review.next": {"node": "ads-business", "stage": "review", "kind": "click", "standalone": True},
    "link.skip": {"node": "ads-business", "stage": "link", "kind": "click", "standalone": True},
    "goal.account": {"node": "ads-business", "stage": "goal", "kind": "click", "standalone": True},
    "leave.confirm": {"node": "ads-business", "stage": "leave", "kind": "click", "standalone": True},
    "settings.continue": {
        "node": "ads-settings",
        "stage": "settings",
        "kind": "click",
        "standalone": False,
    },
    "billing.submit": {"node": "ads-billing", "stage": "billing", "kind": "click", "standalone": False},
    "payment.save": {"node": "ads-billing", "stage": "payment", "kind": "click", "standalone": False},
    "tag.later": {"node": "ads-verification", "stage": "tag", "kind": "click", "standalone": True},
    "receipt.dismiss": {
        "node": "ads-verification",
        "stage": "receipt",
        "kind": "click",
        "standalone": True,
    },
}
for _stage, _node, _fields in (
    ("billing", "ads-billing", ("name", "street", "city", "state", "zip")),
    ("payment", "ads-billing", ("card_number", "expiry", "cvv", "name")),
    ("identity", "ads-verification", ("full_name", "street", "city", "state", "zip", "dob", "ssn")),
):
    for _field in _fields:
        ADS_CONTROLS[f"{_stage}.{_field}"] = {
            "node": _node,
            "stage": _stage,
            "kind": "fill",
            "standalone": False,
        }
_NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def _node_data(label: str, data: dict) -> dict:
    if not isinstance(data, dict) or data.get("disableBlock"):
        raise ValueError("请检查工作流节点，并启用全部开户步骤")
    if label == "trigger":
        if data.get("type") != "manual" or data.get("parameters"):
            raise ValueError("请选择手动触发器，任务资料由执行端提供")
        return {"type": "manual"}
    if label == "ads-review":
        interval = data.get("intervalSeconds", 15)
        if type(interval) is not int or not 10 <= interval <= 60:
            raise ValueError("审核刷新间隔必须为 10 至 60 秒的整数")
        return {"intervalSeconds": interval}
    return {}


def normalize_graph(definition: dict) -> dict:
    """Check the entire sequence and copy only fields interpreted by the Ads executor."""
    if not isinstance(definition, dict):
        raise ValueError("请选择 Automa 导出的工作流文件")
    graph = definition.get("drawflow", definition)
    if not isinstance(graph, dict):
        raise ValueError("工作流图格式无效")
    if "schemaVersion" in graph:
        version = graph["schemaVersion"]
        if type(version) is not int or version != EDITABLE_SCHEMA:
            raise ValueError("不支持该工作流格式版本")
        return _normalize_editable(graph)
    return _normalize_legacy(graph)


def _link(source: str, target: str) -> dict:
    return {
        "source": source,
        "target": target,
        "sourceHandle": f"{source}-output-1",
        "targetHandle": f"{target}-input-1",
    }


def _normalize_legacy(graph: dict) -> dict:
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or len(nodes) != len(NODE_LABELS):
        raise ValueError("工作流需包含完整的 Google Ads 开户步骤")
    if not isinstance(edges, list) or len(edges) != len(nodes) - 1:
        raise ValueError("请按开户顺序连接全部工作流节点")

    by_label = {}
    seen_ids = set()
    for node in nodes:
        if not isinstance(node, dict) or node.get("label") not in NODE_LABELS:
            raise ValueError("工作流包含未支持的节点")
        uid, label = node.get("id"), node["label"]
        if not isinstance(uid, str) or not _NODE_ID.fullmatch(uid):
            raise ValueError("工作流节点标识无效")
        if uid in seen_ids or label in by_label:
            raise ValueError("工作流节点重复")
        seen_ids.add(uid)
        by_label[label] = {"id": uid, "label": label, "data": _node_data(label, node.get("data", {}))}

    ordered = [by_label[label] for label in NODE_LABELS]
    links = []
    for previous, following in zip(ordered, ordered[1:]):
        link = _link(previous["id"], following["id"])
        if not any(isinstance(edge, dict) and link.items() <= edge.items() for edge in edges):
            raise ValueError("请按开户顺序连接每个节点的第一个输出端和输入端")
        links.append(link)
    return {"nodes": ordered, "edges": links}


def _visible_label(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) > 100
        or any(char in "<>" or not char.isprintable() for char in value)
    ):
        raise ValueError("控件名称须为不超过 100 字的单行可见文字")
    return value.strip()


def _editable_data(label: str, data: dict) -> dict:
    if not isinstance(data, dict) or data.get("disableBlock"):
        raise ValueError("请检查并启用工作流节点")
    if label == "ads-action":
        control = data.get("control")
        if not isinstance(control, str) or not ADS_CONTROLS.get(control, {}).get("standalone"):
            raise ValueError("请选择可用的 Google Ads 独立动作")
        return {"control": control, "label": _visible_label(data.get("label", ""))}

    canonical = _node_data(label, data)
    actions = data.get("actions", {})
    if not isinstance(actions, dict):
        raise ValueError("节点动作格式无效")
    overrides = {}
    for control, name in actions.items():
        if ADS_CONTROLS.get(control, {}).get("node") != label:
            raise ValueError("动作与所属 Google Ads 节点不一致")
        if name := _visible_label(name):
            overrides[control] = name
    if overrides:
        canonical["actions"] = overrides
    return canonical


def _normalize_editable(graph: dict) -> dict:
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 40:
        raise ValueError("工作流须包含 2 至 40 个节点")
    if not isinstance(edges, list) or len(edges) != len(nodes) - 1:
        raise ValueError("请将工作流节点连接成一条完整路径")

    by_id = {}
    builtins = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError("工作流节点无效")
        uid, label = node.get("id"), node.get("label")
        if not isinstance(uid, str) or not _NODE_ID.fullmatch(uid) or uid in by_id:
            raise ValueError("工作流节点标识无效或重复")
        if label != "ads-action":
            if label not in NODE_LABELS or label in builtins:
                raise ValueError("工作流包含未支持或重复的节点")
            builtins[label] = uid
        by_id[uid] = {"id": uid, "label": label, "data": _editable_data(label, node.get("data", {}))}

    outgoing = {}
    incoming = set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise ValueError("工作流连线格式无效")
        source, target = edge.get("source"), edge.get("target")
        if not isinstance(source, str) or not isinstance(target, str):
            raise ValueError("工作流连线端点无效")
        link = _link(source, target)
        if (
            source == target
            or source not in by_id
            or target not in by_id
            or source in outgoing
            or target in incoming
            or not link.items() <= edge.items()
        ):
            raise ValueError("请连接每个节点的第一个输出端和输入端，避免分支和重复连线")
        outgoing[source] = link
        incoming.add(target)

    current = builtins.get("trigger")
    if current is None or current in incoming:
        raise ValueError("请将唯一的手动触发器放在工作流开头")
    ordered, links = [by_id[current]], []
    while current in outgoing:
        link = outgoing[current]
        links.append(link)
        current = link["target"]
        ordered.append(by_id[current])
    if len(ordered) != len(nodes):
        raise ValueError("请将所有节点接入手动触发器后的单一路径")
    return {"schemaVersion": EDITABLE_SCHEMA, "nodes": ordered, "edges": links}


def graph_digest(graph: dict) -> str:
    data = json.dumps(graph, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()
