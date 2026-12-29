"""Exercise the actual desktop controls against one explicitly selected test profile.

Run next to the staged Windows GUI with its test-only embedded python.exe.
Use a fresh working directory. Only synthetic previews and redacted summaries.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path


def report(**values):
    print(json.dumps(values, ensure_ascii=True), flush=True)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def run(args, root):
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication

    from client import storage, workflows
    from client.ui import Window
    from client.workflows import bundle

    app = QApplication([])
    app.setStyle("Fusion")
    if args.evidence:
        # The Windows offscreen platform doesn't enumerate the desktop font collection.
        directory = Path(os.environ["WINDIR"]) / "Fonts"
        for filename in ("msyh.ttc", "msyhbd.ttc"):
            if (directory / filename).is_file():
                QFontDatabase.addApplicationFont(str(directory / filename))
        require("Microsoft YaHei UI" in QFontDatabase.families(), "offscreen font unavailable")
        app.setFont(QFont("Microsoft YaHei UI"))
    storage.initialize(root)
    window = Window(root, preview=True)
    window.resize(1110, 740)
    window.hub.api.list_timeout = 90

    def settle():
        deadline = time.monotonic() + 480
        while window._active:
            app.processEvents()
            require(time.monotonic() < deadline, "timeout")
            time.sleep(0.02)
        app.processEvents()

    def stage(text):
        report(progress=text)

    try:
        window.show()
        window.start()
        window.navigation.button(3).click()
        window.polling.stop()
        window.workflow_progress.connect(stage)
        settle()
        view = window.workflow
        require(window._hub_ready, "hub unavailable")
        require(view.environment.findData(args.environment) >= 0, "environment unavailable")
        report(environment=args.environment, extension=bundle.VERSION, ready=True)
        for flow, key, name, group in (
            ("registration", "AM-2401", "演示成员甲", ""),
            ("grouped", "AM-2402", "演示成员乙", "对照组"),
        ):
            view.environment.setCurrentIndex(view.environment.findData(args.environment))
            view.flow.setCurrentIndex(view.flow.findData(flow))
            require(view.environment.currentData() == args.environment, "selection changed")
            view.key.setText(key)
            view.name.setText(name)
            if group:
                view.group.setCurrentText(group)
            require(view.run.isEnabled(), "run disabled")
            count = len(workflows.history(root))
            view.run.click()
            require(not view.run.isEnabled(), "duplicate guard")
            view.run.click()
            settle()
            rows = workflows.history(root)
            require(len(rows) == count + 1, "history count")
            row = rows[0]
            expected = f"【{group}】{name}" if group else name
            matched = key in view.details.text() and expected in view.details.text()
            report(
                flow=flow,
                outcome=row["outcome"],
                returned=matched,
                released=storage.is_idle(root),
                history=len(rows),
            )
            if row["outcome"] != "previewed" or row["needs_check"]:
                # Use only the known display-safe application messages.
                report(reason=view.status.text(), note=view.details.text().splitlines()[-1])
            require(row["container_code"] == args.environment and row["workflow_id"] == flow, "identity")
            require(matched and row["outcome"] == "previewed", "missing preview")
            require(not row["needs_check"] and storage.is_idle(root), "cleanup")
            require(
                window.hub.api.statuses([args.environment])[args.environment].code == "3", "not closed"
            )
            require(view.recent.rowCount() == len(rows), "history UI")
            if args.evidence:
                # Grab only the result panel, excluding other environments and accounts.
                require(
                    view.details.parentWidget().grab().save(str(root / (flow + ".png"))),
                    "capture failed",
                )
        require(
            len({record["run_id"] for record in workflows.history(root)}) == 2, "duplicate correlation"
        )
        # Reopen the store and verify that actual form values weren't persisted.
        storage.initialize(root)
        require(len(workflows.history(root)) == 2, "restart history")
        raw = (root / "client.db").read_bytes()
        for value in ("AM-2401", "AM-2402", "演示成员甲", "演示成员乙", "ws://"):
            require(value.encode() not in raw, "unexpected stored payload")
        report(passed=True, offscreen=True, submitted=False, history_restored=True, redacted=True)
    finally:
        window.shutdown()
        window.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--environment", required=True)
    parser.add_argument("--evidence", action="store_true")
    args = parser.parse_args()
    if not args.environment.isascii() or not args.environment.isdecimal():
        parser.error("one numeric environment ID required")
    root = Path.cwd() / "qa-data"
    root.mkdir(exist_ok=False)
    os.environ["AM_CLIENT_DIR"] = str(root)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.frozen = True
    qt = Path(sys.executable).parent / "packages/PySide6"
    os.environ["QT_PLUGIN_PATH"] = str(qt / "plugins")
    with os.add_dll_directory(str(qt)):
        run(args, root)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        report(failed=type(exc).__name__, check=str(exc) if type(exc) is RuntimeError else "")
        sys.exit(1)
