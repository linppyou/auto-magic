"""Render the offline Ads walkthrough and the extension page from the same notes."""

import base64
import hashlib
import json
import re
from html import escape
from pathlib import Path
from urllib.parse import quote_from_bytes

ROOT = Path(__file__).resolve().parent
DIAGRAM = ROOT / "ads-before-ssn.automa.json"
PAGE = "ads-before-ssn.html"
SCRIPT = ROOT / "extension" / "ads-guide.js"

STEPS = {
    "trigger": ("客户端", "已有环境"),
    "ads-target": ("实测 · 临时扩展", "Google 应用菜单"),
    "ads-business": ("实测 · 本地修复", "Set up an account only"),
    "ads-settings": ("实测 · 已确认", "US / Los Angeles / USD"),
    "ads-billing": ("实测 · 辅助脚本", "后台已可访问"),
    "ads-verification": ("手动继续 · 待核对", "SSN 表单入口"),
}


def _text(value: str) -> str:
    # The installed guide has no access to repository-relative links.
    value = re.sub(r"\[([^]]+)\]\([^)]+\)", r"<b>\1</b>", escape(value))
    value = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", value)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", value)


def _rows(notes: str, heading: str) -> list[list[str]]:
    section = notes.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
    table = [line for line in section.splitlines() if line.startswith("|")]
    return [[col.strip() for col in line.strip("|").split("|")] for line in table[2:]]


def _pairs(rows: list[list[str]]) -> str:
    return "".join(
        f'<div class="pair"><dt>{_text(name)}</dt><dd>{_text(body)}</dd></div>' for name, body in rows
    )


def render(diagram: bytes, *, standalone: bool) -> bytes:
    chart = json.loads(diagram)
    labels = [n["label"] for n in chart["drawflow"]["nodes"] if n["type"] == "BlockBasic"]
    if chart.get("isDisabled") is not True or labels != list(STEPS):
        raise ValueError("请核对开户流程图的节点顺序和停用状态。")

    notes = (ROOT / "ads-before-ssn.md").read_text(encoding="utf-8")
    links, cards = [], []
    for index, (label, row) in enumerate(zip(labels, _rows(notes, "本次路径"), strict=True), 1):
        stage, operation, result = row
        number, title = stage.split(" · ", 1)
        if number != f"{index:02}":
            raise ValueError("开户流程图和步骤说明的编号不一致。")
        badge, subtitle = STEPS[label]
        links.append(
            f'<a href="#s{number}" class="step"><span class="disc">{number}</span>'
            f"<span>{escape(title)}<small>{subtitle}</small></span></a>"
        )
        cards.append(
            f'<section class="card" id="s{number}">'
            f'<div class="title"><h2><span>{number}</span>{escape(title)}</h2>'
            f'<span class="badge">{badge}</span></div><p>{_text(operation)}</p>'
            f'<div class="evidence"><b>实测结果</b><span>{_text(result)}</span></div>'
            f'<div class="id">{label}</div></section>'
        )
    links.append('<a class="extra" href="#inputs">参数与分支</a>')
    links.append('<a class="extra" href="#scope">版本与实现</a>')
    download = DIAGRAM.name
    scripts = "'self'"
    script = f'<script src="{SCRIPT.name}"></script>'
    if standalone:
        download = "data:application/json;charset=utf-8," + quote_from_bytes(diagram, safe="")
        source = SCRIPT.read_text(encoding="utf-8")
        digest = base64.b64encode(hashlib.sha256(source.encode()).digest()).decode("ascii")
        scripts = f"'sha256-{digest}'"
        script = f"<script>{source}</script>"
    branch = next(line for line in notes.splitlines() if line.startswith("**分支区分**"))
    values = {
        "DOWNLOAD": download,
        "LEAD": _text(notes.split("\n\n", 2)[1]),
        "STEPS": "".join(links),
        "CARDS": "".join(cards),
        "PARAMS": _pairs(_rows(notes, "运行参数与分支")),
        "CODE": _pairs(_rows(notes, "实测与代码的对应关系")),
        "BRANCH": _text(branch.removeprefix("**分支区分**").strip()),
        "SCRIPTS": scripts,
        "SCRIPT": script,
    }
    template = (ROOT / "guide.html").read_text(encoding="utf-8")
    return re.sub(r"@@([A-Z]+)@@", lambda m: values[m[1]], template).encode("utf-8")
