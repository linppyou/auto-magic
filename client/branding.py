"""Shared shell identity and artwork for Qt and the Windows packaging tools."""

import ctypes
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtGui import QIcon, QImage

APP_USER_MODEL_ID = "PPSpace.AutoMagic.Desktop"
ICON_SIZES = (16, 20, 24, 28, 32, 40, 48, 64, 96, 128, 256)

# The desktop must also work with no web assets on disk. See test_branding.py.
LOGO_SVG = b"""<svg width="48" height="48" viewBox="0 0 48 48" xmlns="http://www.w3.org/2000/svg">
  <path fill="#182BB5" d="M18 7h5l4.6 34H18l-4-28Z"/>
  <path fill="#182BB5" d="M36 7h5.5L48 41H37l-5-28Z"/>
  <path fill="#3157FA" d="M0 41 12.5 10.7A6 6 0 0 1 18 7h5L9.1 41Z"/>
  <path fill="#3157FA" d="M18 41 30.5 10.7A6 6 0 0 1 36 7h5.5L27.6 41Z"/>
</svg>"""


def register_windows_identity() -> bool:
    """Call before creating any Qt window, including startup error dialogs."""
    if sys.platform != "win32":
        return False
    try:
        set_id = ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_id.argtypes = [ctypes.c_wchar_p]
        set_id.restype = ctypes.c_long
        return set_id(APP_USER_MODEL_ID) == 0
    except (OSError, AttributeError):
        # The bundled icon remains usable even without taskbar integration.
        return False


def icon_image(size: int) -> "QImage":
    # The fixed launcher imports the identity helper without shipping a second Qt.
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(0)
    paint = QPainter(image)
    QSvgRenderer(LOGO_SVG).render(paint)
    paint.end()
    return image


def application_icon() -> "QIcon":
    from PySide6.QtGui import QIcon, QPixmap

    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(QPixmap.fromImage(icon_image(size)))
    return icon
