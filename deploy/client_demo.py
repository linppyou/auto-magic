"""Interactive desktop demo. Uses a temporary profile and locally simulated browsers."""

import argparse
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QTimer

from client import storage
from client.__main__ import create_application
from client.hubstudio.api import ENVIRONMENT_PAGE_SIZE, EnvironmentDetails, EnvironmentPage, Row
from client.ui import Window

# The addresses below belong to the documentation networks.
_SAMPLES = [
    (
        "西雅图 · 品牌站",
        "北美运营",
        "搜索、品牌",
        "已打开",
        "Windows",
        "192.0.2.18",
        "美国 · 西雅图",
        "主站搜索广告",
    ),
    (
        "伦敦 · 家居旗舰店",
        "欧洲业务",
        "家居、零售",
        "已关闭",
        "macOS",
        "198.51.100.24",
        "英国 · 伦敦",
        "春季家居上新",
    ),
    (
        "东京 · 设计工作室",
        "亚太市场",
        "设计",
        "使用中",
        "Windows",
        "203.0.113.36",
        "日本 · 东京",
        "设计组共用",
    ),
    (
        "多伦多 · 独立站",
        "北美运营",
        "独立站",
        "已关闭",
        "Windows",
        "192.0.2.57",
        "加拿大 · 多伦多",
        "英文及法文素材",
    ),
    (
        "新加坡 · 移动端",
        "亚太市场",
        "移动端、电商",
        "已打开",
        "Android",
        "203.0.113.68",
        "新加坡",
        "移动端落地页",
    ),
    (
        "柏林 · 户外用品",
        "欧洲业务",
        "户外",
        "需检查",
        "macOS",
        "198.51.100.72",
        "德国 · 柏林",
        "检查最近登录状态",
    ),
    (
        "洛杉矶 · 新品推广",
        "北美运营",
        "新品、推广",
        "已关闭",
        "Windows",
        "192.0.2.89",
        "美国 · 洛杉矶",
        "新品首发\n素材已确认",
    ),
    (
        "悉尼 · 生活方式",
        "亚太市场",
        "家居",
        "已关闭",
        "macOS",
        "203.0.113.94",
        "澳大利亚 · 悉尼",
        "官网首页与专题页",
    ),
    (
        "纽约 · 创意工坊",
        "北美运营",
        "设计、品牌",
        "已关闭",
        "Windows",
        "192.0.2.104",
        "美国 · 纽约",
        "创意组日常维护",
    ),
    (
        "巴黎 · 春季专题",
        "欧洲业务",
        "春季",
        "已打开",
        "macOS",
        "198.51.100.106",
        "法国 · 巴黎",
        "法语站",
    ),
    (
        "大阪 · 移动端预览",
        "亚太市场",
        "预览",
        "已关闭",
        "iPhone",
        "203.0.113.121",
        "日本 · 大阪",
        "竖版素材",
    ),
    ("测试环境 · 待分组", "", "", "已关闭", "", "", "", ""),
]


def sample_rows():
    now = datetime.now()
    rows = []
    for i, (name, group, tags, state, system, ip, place, remark) in enumerate(_SAMPLES):
        details = EnvironmentDetails(
            serial=str(101 + i),
            group=group,
            labels=tuple(tags.split("、")) if tags else (),
            remark=remark,
            core=str(143 - i % 3),
            system=system,
            proxy_type="HTTPS" if i % 3 == 1 else "SOCKS5",
            ip=ip,
            location=place,
            opened=(now - timedelta(minutes=6 + i * i * 28)).strftime("%Y-%m-%d %H:%M:%S") if ip else "",
            created=(now - timedelta(days=60 - i)).strftime("%Y-%m-%d %H:%M:%S"),
        )
        action = {"已打开": "关闭", "已关闭": "打开"}.get(state, "")
        reason = {"使用中": "其他会话正在使用", "需检查": "请核对环境状态"}.get(
            state, "仅模拟浏览器启停"
        )
        rows.append(Row(str(2086240128 + i * 17), name, state, reason, action, details))
    return rows


class DemoBrowsers:
    def __init__(self):
        self.rows = sample_rows()
        self.api = self

    def list_groups(self):
        return sorted({row.details.group for row in self.rows})

    def environment_page(self, page=1, *, field="name", query="", group=None, **kwargs):
        def matches(row):
            if group is not None and row.details.group != group:
                return False
            value = {"name": row.name, "id": row.code}.get(field, getattr(row.details, field, ""))
            return query.casefold() in value.casefold()

        selected = [row for row in self.rows if matches(row)]
        start = (page - 1) * ENVIRONMENT_PAGE_SIZE
        return EnvironmentPage(selected[start : start + ENVIRONMENT_PAGE_SIZE], len(selected), page)

    def refresh_environment_page(self, result, **kwargs):
        by_code = {row.code: row for row in self.rows}
        return replace(result, rows=[by_code[row.code] for row in result.rows])

    def reconcile_offpage_holds(self, visible_codes):
        return None

    def _toggle(self, code, opened):
        for index, row in enumerate(self.rows):
            if row.code == code:
                if row.action != ("打开" if opened else "关闭"):
                    raise storage.ClientError("演示环境当前不可执行此操作。")
                info = row.details
                if opened:
                    info = replace(info, opened=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                state, action = ("已打开", "关闭") if opened else ("已关闭", "打开")
                self.rows[index] = replace(row, state=state, action=action, details=info)
                return f"已模拟{'打开' if opened else '关闭'}「{row.name}」。"
        raise storage.ClientError("请使用列表中的演示环境 ID。")

    def open(self, code, *, expected_team=None):
        return self._toggle(code, True)

    def close(self, code, *, expected_team=None):
        return self._toggle(code, False)


class DemoWindow(Window):
    def __init__(self, root: Path):
        super().__init__(root)
        self.hub = DemoBrowsers()
        self.setWindowTitle("Auto Magic · 离线演示")
        self.server.clear()
        self.alias.setText("演示设备")
        self.alias_label.setText("离线演示")
        self.alias_label.setToolTip("使用虚构数据，浏览器启停仅在本窗口模拟")
        self.set_account_enabled(False)
        self.account_hint.setText("离线演示使用临时数据，登录、上报和更新已停用。")
        self.update_note.setText("离线演示期间不检查或安装更新。")

    def _login(self):
        # Also block the Enter-key path. No credentials or remote services in this demo.
        return

    def set_account_enabled(self, enabled):
        super().set_account_enabled(False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshot", type=Path, help="离屏保存 PNG 预览后退出")
    args = parser.parse_args()
    if args.screenshot:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = create_application()
    with TemporaryDirectory(prefix="auto-magic-demo-") as folder:
        root = Path(folder)
        storage.initialize(root)
        window = DemoWindow(root)
        if args.screenshot:
            window.resize(1440, 840)

            def save():
                if window.table.rowCount() == len(_SAMPLES):
                    app.exit(0 if window.grab().save(str(args.screenshot), "PNG") else 1)
                else:
                    app.exit(1)

            def on_finished(name, *_):
                if name == "refresh":
                    QTimer.singleShot(0, window, save)

            window.finished.connect(on_finished)
            QTimer.singleShot(10_000, lambda: app.exit(1))
        window.show()
        window.start()
        try:
            return app.exec()
        finally:
            window.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
