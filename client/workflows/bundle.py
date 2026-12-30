"""Trusted, immutable Automa installations and the bundled fallback."""

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from zlib import error as CompressionError

from filelock import FileLock, Timeout

from contracts.plugin_manifest import EXTENSION_ID as EXTENSION_ID
from contracts.plugin_manifest import plugin_manifest
from contracts.plugin_release import (
    MAX_METADATA_BYTES,
    PROTOCOL,
    compatible,
    validate_plugin_archive,
    verify_plugin_bundle,
)
from contracts.release import version_tuple

from ..storage import ClientError
from ..version import APP_VERSION

VERSION = "0.3.18"
RUNTIME_VERSION = "1.29.12 / Auto Magic " + VERSION
PACKAGE = f"auto-magic-preview-{VERSION}.zip"
DIGEST = "57cdcae5155bd3a0a37bbb84e3bcddb847e2fbcf622cb87a6c5a064a28805227"
_DIGEST = re.compile("[0-9a-f]{64}")
_INVALID_INSTALL = "已安装插件的签名、文件或更新记录校验失败。"


@dataclass(frozen=True)
class Installation:
    path: Path
    version: str
    version_name: str
    digest: str


def trust_root(data_dir: Path) -> Path:
    if getattr(sys, "frozen", False):
        versions = Path(sys.executable).resolve().parent.parent
        if versions.name == "versions":
            return versions.parent / "root.json"
    # Source runs and portable previews may provision a root out of band.
    return data_dir / "root.json"


def extensions_dir(data_dir: Path) -> Path:
    directory = data_dir / "extensions"
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("插件目录不能使用链接")
    return directory


def packages_dir(data_dir: Path) -> Path:
    directory = extensions_dir(data_dir) / "packages"
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("插件目录不能使用链接")
    return directory


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        value = stream.read(limit + 1)
    if not 0 < len(value) <= limit:
        raise ValueError
    return value


def _installed_policy(data_dir: Path, digest: str, *, verify_package=False) -> dict:
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError
    directory = packages_dir(data_dir) / digest
    archive = directory / "package.zip"
    if directory.is_symlink() or directory.is_junction():
        raise ValueError
    if verify_package and (archive.is_symlink() or not archive.is_file()):
        raise ValueError
    metadata = _read(directory / "metadata.json", MAX_METADATA_BYTES)
    policy = verify_plugin_bundle(
        metadata, archive if verify_package else None, trust_root(data_dir), allow_expired=True
    )
    if policy["sha256"] != digest or (verify_package and archive.stat().st_size != policy["size"]):
        raise ValueError
    return policy


def selected_policy(data_dir: Path) -> dict | None:
    """Read the latest accepted release, including its rollback protection."""
    try:
        pointer = extensions_dir(data_dir) / "current.json"
        if not pointer.exists() and not pointer.is_symlink():
            return None
        selection = json.loads(_read(pointer, 1024))
        if not isinstance(selection, dict) or set(selection) != {"sha256", "revision", "version"}:
            raise ValueError
        policy = _installed_policy(data_dir, selection["sha256"])
        if type(selection["revision"]) is not int or any(policy[k] != v for k, v in selection.items()):
            raise ValueError
        return policy
    except (OSError, ValueError, RecursionError):
        raise ClientError(_INVALID_INSTALL) from None


def _active_policy(data_dir: Path) -> dict | None:
    policy = selected_policy(data_dir)
    if (
        policy
        and version_tuple(policy["version"]) > version_tuple(VERSION)
        and compatible(policy, APP_VERSION, PROTOCOL)
    ):
        return policy
    return None


def active_version(data_dir: Path) -> str:
    policy = _active_policy(data_dir)
    return policy["version"] if policy else VERSION


def installed(data_dir: Path, digest: str, *, expected: dict | None = None) -> Installation:
    """Verify the exact installed revision, even if a newer revision is active."""
    try:
        policy = _installed_policy(data_dir, digest, verify_package=True)
        if expected is not None and policy != expected:
            raise ValueError
        if not compatible(policy, APP_VERSION, PROTOCOL):
            raise ClientError("原浏览器的插件与当前客户端不兼容，请核对原任务。")
        directory = packages_dir(data_dir) / digest
        destination = directory / "extension"
        with zipfile.ZipFile(directory / "package.zip") as package:
            validate_plugin_archive(package)
            version_name = plugin_manifest(package, policy["version"])
            verify_tree(package, destination)
        return Installation(destination.resolve(), policy["version"], version_name, digest)
    except (OSError, ValueError, zipfile.BadZipFile, RuntimeError, CompressionError):
        raise ClientError(_INVALID_INSTALL) from None


def active(data_dir: Path) -> Installation:
    policy = _active_policy(data_dir)
    if policy:
        return installed(data_dir, policy["sha256"], expected=policy)
    return _bundled(data_dir)


def _bundled(data_dir: Path) -> Installation:
    return Installation(prepare(data_dir).resolve(), VERSION, RUNTIME_VERSION, DIGEST)


def for_running_browser(data_dir: Path, extension_path: str) -> Installation:
    """Resolve only a path previously launchable by this executor."""
    try:
        folder = packages_dir(data_dir).resolve()
        relative = Path(extension_path).relative_to(folder)
    except ValueError:
        relative = None
    if relative is not None:
        if len(relative.parts) != 2 or relative.parts[1] != "extension":
            raise ClientError("原实例加载了其他版本的扩展，请先核对。")
        installation = installed(data_dir, relative.parts[0])
    else:
        installation = _bundled(data_dir)
    if str(installation.path) != extension_path:
        raise ClientError("原实例加载了其他版本的扩展，请先核对。")
    return installation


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
    try:
        directory = extensions_dir(data_dir)
        target = directory / ("automa-" + DIGEST[:16])
        directory.mkdir(mode=0o700, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            with FileLock(directory / "bundled-extract.lock", timeout=15):
                if target.exists() or target.is_symlink():
                    verify_tree(package, target)
                else:
                    with tempfile.TemporaryDirectory(prefix=".bundled-", dir=directory) as scratch:
                        candidate = Path(scratch) / "extension"
                        unpack(package, candidate)
                        os.rename(candidate, target)
    except (OSError, ValueError, Timeout, zipfile.BadZipFile, CompressionError):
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
    if destination.is_symlink() or destination.is_junction() or not destination.is_dir():
        raise ValueError("扩展目录无效。")
    expected = {i.filename: i for i in package.infolist() if not i.is_dir()}
    actual = set()
    for item in destination.rglob("*"):
        if item.is_symlink() or item.is_junction():
            raise ValueError("扩展目录包含链接，已阻止加载。")
        if item.is_file():
            actual.add(item.relative_to(destination).as_posix())
        elif not item.is_dir():
            raise ValueError("扩展目录包含无效文件，已阻止加载。")
    if expected.keys() != actual:
        raise ValueError("扩展目录与包的文件清单不一致。")
    for name, entry in expected.items():
        local = destination / name
        if local.stat().st_size != entry.file_size or local.read_bytes() != package.read(entry):
            raise ValueError("已解压的扩展内容不匹配，请核实后重新解压。")
    json.loads((destination / "manifest.json").read_bytes())
