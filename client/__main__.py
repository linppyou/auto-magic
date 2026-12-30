"""Windows entry point for both first launch and read-only startup verification."""

import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from filelock import FileLock, Timeout
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMessageBox

from client import storage
from client.branding import application_icon, register_windows_identity
from client.ui import Window
from client.version import APP_VERSION


def self_test(data_dir: Path) -> int:
    # The launcher holds both locks. Never log in, contact Hubstudio or emit a heartbeat.
    if os.environ.get("AM_EXPECTED_VERSION", APP_VERSION) != APP_VERSION:
        return 1
    try:
        # Verify the installed release verifier is importable before committing.
        # It is intentionally loaded lazily on ordinary launches.
        from securesystemslib.signer import SSlibKey
        from tuf.api.metadata import Metadata, Root

        if not all((Metadata, Root, SSlibKey)):
            return 1
        if getattr(sys, "frozen", False):
            from client.workflows.bundle import checked_bytes

            checked_bytes()
            if sys.platform == "win32":
                from client.ads_license_ocr import check_windows_ocr

                check_windows_ocr()
        storage.self_test(data_dir)
        events = data_dir / "updates" / "state.db"
        if events.exists():
            with closing(sqlite3.connect(events.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    return 1
                db.execute("SELECT id, body, blocked FROM events LIMIT 1")
                db.execute("SELECT revision, digest FROM policy LIMIT 1")
        window = Window(data_dir)
        window.ensurePolished()
        window.resize(1110, 740)
        window.grab()
        window.shutdown()
        window.close()
        return 0
    except Exception:
        return 1


def create_application() -> QApplication:
    # Give the window and its launch shortcut one stable identity across upgrades.
    register_windows_identity()
    application = QApplication.instance() or QApplication(sys.argv)
    application.setApplicationName("Auto Magic")
    application.setWindowIcon(application_icon())
    application.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Arial"])
    application.setFont(font)
    return application


def main() -> int:
    # The fixed 1.0.0 updater only allows 60s. During self-test construct the
    # same UI offscreen without waiting for a Windows display or a user session.
    if "--self-test" in sys.argv:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    application = create_application()
    root = storage.client_dir()
    if "--self-test" in sys.argv:
        return self_test(root)
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(root / "app.lock", timeout=0):
            if (root / "updates" / "switch.json").exists():
                raise storage.ClientError("有尚未完成的更新，请通过 Auto Magic 启动器恢复。")
            storage.initialize(root)
            window = Window(root, preview="--preview" in sys.argv)
            window.setWindowIcon(application.windowIcon())
            window.show()
            window.start()
            try:
                return application.exec()
            finally:
                window.shutdown()
    except Timeout:
        QMessageBox.information(None, "Auto Magic", "客户端已运行或正在升级。")
    except storage.ClientError as exc:
        QMessageBox.warning(None, "Auto Magic", str(exc))
    except (OSError, sqlite3.Error):
        QMessageBox.critical(None, "Auto Magic", "无法打开本机数据库，请检查数据目录权限和磁盘空间。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
