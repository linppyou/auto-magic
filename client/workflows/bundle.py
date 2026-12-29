"""Trust anchors for the local Automa package, independent of environment settings."""

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path, PureWindowsPath

from ..storage import ClientError

EXTENSION_ID = "bhfeckjpiklohfnjbafnkpncpkoilajc"
VERSION = "0.3.2"
PACKAGE = f"auto-magic-preview-{VERSION}.zip"
DIGEST = "1e7b47d87a725667dacdedfc3b098547dbbcdc1d30df6623c749faf253b7ac78"


def archive_path() -> Path:
    directory = Path(__file__).resolve().parent
    if getattr(sys, "frozen", False):
        return directory / PACKAGE
    return directory.parents[1] / "dist" / "automa" / PACKAGE


def checked_bytes() -> bytes:
    try:
        data = archive_path().read_bytes()
    except OSError:
        raise ClientError("未找到自部署插件包，请重新安装或构建插件。") from None
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ClientError("自部署插件校验失败，已阻止启动。")
    return data


def prepare(data_dir: Path) -> Path:
    data = checked_bytes()
    target = data_dir / "extensions" / ("automa-" + DIGEST[:16])
    try:
        if target.parent.is_symlink() or target.parent.is_junction():
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            unpack(package, target)
    except (OSError, ValueError, zipfile.BadZipFile):
        raise ClientError("扩展目录不完整、内容不符或不可读，请核实后重新部署。") from None
    return target


def unpack(package: zipfile.ZipFile, destination: Path):
    for name in package.namelist():
        path = PureWindowsPath(name)
        if path.anchor or ".." in path.parts or ":" in name or "\\" in name:
            raise ValueError("扩展内文件名无效。")
    if not destination.exists():
        destination.mkdir(parents=True, exist_ok=False)
        package.extractall(destination)
    verify_tree(package, destination)


def verify_tree(package: zipfile.ZipFile, destination: Path):
    """Check the exact staged tree before launch, including a previously unpacked build."""
    expected = {i.filename for i in package.infolist() if not i.is_dir()}
    actual = set()
    for item in destination.rglob("*"):
        if item.is_symlink() or item.is_junction():
            raise ValueError("扩展目录包含链接，已阻止加载。")
        if item.is_file():
            actual.add(item.relative_to(destination).as_posix())
    if destination.is_symlink() or destination.is_junction() or expected != actual:
        raise ValueError("扩展目录与包的文件清单不一致。")
    for name in expected:
        if (destination / name).read_bytes() != package.read(name):
            raise ValueError("已解压的扩展内容不匹配，请核实后重新解压。")
    json.loads((destination / "manifest.json").read_bytes())
