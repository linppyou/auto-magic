"""Taskbar, application, shortcut and packaged icon regression tests."""

import os
import struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from client import __main__ as desktop
from client import branding
from deploy.cross import resources

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication(["test"])


def test_shell_identity_is_stable(monkeypatch):
    set_id = Mock(return_value=0)
    monkeypatch.setattr(branding, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        branding.ctypes,
        "WinDLL",
        lambda _: SimpleNamespace(SetCurrentProcessExplicitAppUserModelID=set_id),
        raising=False,
    )
    assert branding.register_windows_identity()
    set_id.assert_called_once_with("PPSpace.AutoMagic.Desktop")
    set_id.side_effect = OSError()
    assert not branding.register_windows_identity()


def test_desktop_window_uses_application_icon(qt, monkeypatch, tmp_path):
    # Start the real entry point and inspect the native top-level widget before
    # exiting. Keep the test independent of the user's account and network.
    monkeypatch.setenv("AM_CLIENT_DIR", str(tmp_path))
    monkeypatch.setattr(desktop.sys, "argv", ["AutoMagicApp.exe"])
    observed = []
    monkeypatch.setattr(desktop, "register_windows_identity", lambda: observed.append("register"))

    def no_network(window):
        observed.extend([qt.windowIcon(), window.windowIcon()])
        QTimer.singleShot(0, window.close)

    monkeypatch.setattr(desktop.Window, "start", no_network)
    assert desktop.main() == 0
    assert observed[0] == "register"
    for item in observed[1:]:
        assert {s.width() for s in item.availableSizes()} == set(branding.ICON_SIZES)
        assert item.pixmap(32).toImage().pixelColor(6, 19).name() == "#3157fa"


def test_packaged_icon_matches_qt_and_web(qt, tmp_path):
    assert (ROOT / "web/public/logo.svg").read_bytes().strip() == branding.LOGO_SVG
    resources.write(tmp_path)
    ico = (tmp_path / "AutoMagic.ico").read_bytes()
    binary = (tmp_path / "AutoMagic.res").read_bytes()
    assert struct.unpack_from("<HHH", ico) == (0, 1, len(branding.ICON_SIZES))
    icon = branding.application_icon()
    for idx, pixels in enumerate(branding.ICON_SIZES):
        w, h, _, _, _, bpp, size, offset = struct.unpack_from("<BBBBHHII", ico, 6 + idx * 16)
        assert (w or 256) == (h or 256) == pixels and bpp == 32
        png = ico[offset : offset + size]
        assert png in binary
        frame = QImage.fromData(png)
        assert frame.width() == frame.height() == pixels
        assert frame.pixelColor(0, 0).alpha() == 0
        assert frame.pixelColor(pixels // 5, pixels * 3 // 5).name() == "#3157fa"
        assert frame.pixelColor(pixels * 4 // 5, pixels * 13 // 20).name() == "#182bb5"
        decoded = icon.pixmap(pixels).toImage()
        assert decoded.convertToFormat(
            QImage.Format.Format_ARGB32_Premultiplied
        ) == frame.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def test_shortcuts_use_fixed_launcher_and_model_id():
    nsis = (ROOT / "deploy/cross/setup.nsi").read_text()
    assert 'AutoMagicShortcut "$DESKTOP"' in nsis
    assert 'AutoMagicShortcut "$SMPROGRAMS"' in nsis
    assert '"$INSTDIR\\AutoMagic.exe" "" "$INSTDIR\\AutoMagic.exe" 0' in nsis
    assert "PKEY_AppUserModel_ID" in nsis and '"${APPID}"' in nsis
    inno = (ROOT / "deploy/setup.iss").read_text()
    for location in ("userdesktop", "userprograms"):
        shortcut = next(line for line in inno.splitlines() if "{" + location + "}" in line)
        assert 'IconFilename: "{app}\\AutoMagic.exe"; IconIndex: 0' in shortcut
        assert 'AppUserModelID: "{#AppUserId}"' in shortcut
