"""Signed Automa releases and the portable plugin archive format."""

import stat
from pathlib import Path, PureWindowsPath
from unicodedata import normalize
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from .release import MAX_METADATA_BYTES as MAX_METADATA_BYTES
from .release import _verified_artifact, _verified_target, version_tuple

PLUGIN_ID = "automa"
PROTOCOL = 1
MAX_PACKAGE_BYTES = 32 * 1024**2
MAX_EXTRACTED_BYTES = 128 * 1024**2


def artifact_name(version: str) -> str:
    version_tuple(version)
    return f"{PLUGIN_ID}-{version}.zip"


def compatible(policy: dict, client_version: str, protocol: int) -> bool:
    client = version_tuple(client_version)
    upper = policy["max_client"]
    return (
        protocol == policy["protocol"]
        and client >= version_tuple(policy["min_client"])
        and (upper is None or client <= version_tuple(upper))
    )


def verify_plugin_bundle(
    metadata: bytes, package: Path | None, root: Path, *, allow_expired: bool = False
) -> dict:
    """Verify the Automa namespace and policy using a provisioned public root.

    For an installed release only, allow the timestamp, snapshot and targets to
    expire. Root expiry, signatures, version links, hashes and policy still apply.
    """
    try:
        target = _verified_target(metadata, root, allow_expired=allow_expired)
        policy = target.custom
        if set(policy) != {"plugin", "version", "revision", "protocol", "min_client", "max_client"}:
            raise ValueError
        if policy["plugin"] != PLUGIN_ID or target.path != artifact_name(policy["version"]):
            raise ValueError
        if type(policy["protocol"]) is not int or not 1 <= policy["protocol"] < 2**31:
            raise ValueError
        if not compatible(policy, policy["min_client"], policy["protocol"]):
            raise ValueError
        return _verified_artifact(target, package, MAX_PACKAGE_BYTES)
    except Exception as exc:
        raise ValueError("插件签名、有效期、版本策略或压缩包校验失败") from exc


def validate_plugin_archive(package: ZipFile) -> int:
    """Reject archives whose members cannot be safely unpacked on both platforms."""
    entries = package.infolist()
    size = sum(item.file_size for item in entries)
    if len(entries) > 10_000 or size > MAX_EXTRACTED_BYTES:
        raise ValueError("插件解压后过大")
    seen = set()
    names = {}
    for item in entries:
        name = item.filename
        path = PureWindowsPath(name)
        kind = stat.S_IFMT(item.external_attr >> 16)
        if (
            not path.parts
            or path.anchor
            or name != item.orig_filename
            or name != path.as_posix() + ("/" if item.is_dir() else "")
            or any(
                part in (".", "..")
                or part.endswith((" ", "."))
                or PureWindowsPath(part).is_reserved()
                or any(char in '<>:"|?*' or ord(char) < 32 for char in part)
                for part in path.parts
            )
            or kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
            or item.flag_bits & 1
            or item.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            or name in seen
        ):
            raise ValueError("插件文件路径或格式无效")
        seen.add(name)
        for member in (path, *path.parents[:-1]):
            entry = (member.as_posix(), member != path or item.is_dir())
            key = normalize("NFC", entry[0]).casefold()
            if names.setdefault(key, entry) != entry:
                raise ValueError("插件文件路径存在冲突")
    try:
        info = package.getinfo("manifest.json")
        if not 0 < info.file_size <= 256 * 1024:
            raise ValueError
    except (KeyError, ValueError) as exc:
        raise ValueError("插件缺少有效的扩展清单") from exc
    return size
