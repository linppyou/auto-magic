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
        source, target = previous["id"], following["id"]
        link = {
            "source": source,
            "target": target,
            "sourceHandle": f"{source}-output-1",
            "targetHandle": f"{target}-input-1",
        }
        if not any(isinstance(edge, dict) and link.items() <= edge.items() for edge in edges):
            raise ValueError("请按开户顺序连接每个节点的第一个输出端和输入端")
        links.append(link)
    return {"nodes": ordered, "edges": links}


def graph_digest(graph: dict) -> str:
    data = json.dumps(graph, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()
