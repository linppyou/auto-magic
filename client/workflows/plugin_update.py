"""Download and activate a signed Automa release for subsequent browser launches."""

import json
import os
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

import httpx
from filelock import FileLock, Timeout

from contracts.plugin_manifest import plugin_manifest
from contracts.plugin_release import (
    MAX_METADATA_BYTES,
    PLUGIN_ID,
    PROTOCOL,
    compatible,
    validate_plugin_archive,
    verify_plugin_bundle,
)
from contracts.release import version_tuple

from .. import reporting, storage
from ..storage import ClientError
from ..updater.state import atomic_json
from ..version import APP_VERSION
from . import bundle


def _target(api: httpx.Client, root: Path) -> tuple[dict, bytes] | None:
    body = bytearray()
    with api.stream("GET", "check") as response:
        if response.status_code == 404:
            raise ClientError("当前总控尚未提供插件更新接口。")
        response.raise_for_status()
        for chunk in response.iter_bytes(64 * 1024):
            if len(body) + len(chunk) > 2 * MAX_METADATA_BYTES:
                raise ValueError
            body.extend(chunk)
    payload = json.loads(body)
    if not isinstance(payload, dict) or "metadata" not in payload:
        raise ValueError
    if payload["metadata"] is None:
        return None
    metadata = json.dumps(payload["metadata"], ensure_ascii=False).encode("utf-8")
    policy = verify_plugin_bundle(metadata, None, root)
    if not compatible(policy, APP_VERSION, PROTOCOL):
        raise ClientError("插件与当前客户端版本不兼容。")
    return policy, metadata


def _download(api: httpx.Client, folder: Path, policy: dict, metadata: bytes, root: Path):
    archive = folder / "package.zip"
    with api.stream("GET", "packages/" + policy["artifact_id"]) as response, archive.open("xb") as file:
        response.raise_for_status()
        for chunk in response.iter_bytes(256 * 1024):
            if file.tell() + len(chunk) > policy["size"]:
                raise ValueError
            file.write(chunk)
        file.flush()
        os.fsync(file.fileno())
    verify_plugin_bundle(metadata, archive, root)
    with ZipFile(archive) as package:
        validate_plugin_archive(package)
        plugin_manifest(package, policy["version"])
        bundle.unpack(package, folder / "extension")
    with (folder / "metadata.json").open("xb") as file:
        file.write(metadata)
        file.flush()
        os.fsync(file.fileno())


def _apply(api: httpx.Client, data_dir: Path, profile: storage.Profile) -> tuple[str, bool]:
    root = bundle.trust_root(data_dir)
    target = _target(api, root)
    current = bundle.selected_policy(data_dir)
    if not target:
        return bundle.active_version(data_dir), False
    policy, metadata = target
    version, revision, digest = (policy[key] for key in ("version", "revision", "sha256"))
    if current:
        current_version = version_tuple(current["version"])
        if (
            revision < current["revision"]
            or (revision == current["revision"] and current != policy)
            or (revision > current["revision"] and version_tuple(version) <= current_version)
        ):
            raise ClientError("插件发布的版本或签名修订号发生回退，已保留当前版本。")
    if version_tuple(version) <= version_tuple(bundle.VERSION):
        return bundle.active_version(data_dir), False
    if policy == current:
        bundle.installed(data_dir, digest, expected=policy)
        return version, False

    packages = bundle.packages_dir(data_dir)
    packages.mkdir(mode=0o700, exist_ok=True)
    destination = packages / digest
    with tempfile.TemporaryDirectory(prefix=".download-", dir=packages) as staging:
        candidate = Path(staging) / "candidate"
        if not destination.exists() and not destination.is_symlink():
            candidate.mkdir(mode=0o700)
            _download(api, candidate, policy, metadata, root)
            candidate.rename(destination)
        # A candidate may already exist after an interrupted installation.
        bundle.installed(data_dir, digest, expected=policy)
        with storage.operation(data_dir):
            if storage.profile(data_dir) != profile:
                raise ClientError("总控登录已变化，请重新检查插件更新。")
            atomic_json(
                bundle.extensions_dir(data_dir) / "current.json",
                {"version": version, "revision": revision, "sha256": digest},
            )
    return version, True


def sync(data_dir: Path) -> tuple[str, bool]:
    """Check and install one compatible release without switching open browsers."""
    profile = storage.profile(data_dir)
    if not profile.member or not profile.token_ref:
        raise ClientError("请先登录总控，再检查插件更新。")
    try:
        directory = bundle.extensions_dir(data_dir)
        directory.mkdir(mode=0o700, exist_ok=True)
        with FileLock(directory / "plugin-update.lock", timeout=0):
            with httpx.Client(
                base_url=f"{reporting.origin(profile.server_url)}/api/v1/plugins/{PLUGIN_ID}/",
                params={"client_version": APP_VERSION, "protocol": PROTOCOL},
                headers={"Authorization": "Bearer " + reporting.credentials(profile)},
                timeout=httpx.Timeout(30, connect=5),
                trust_env=False,
            ) as api:
                return _apply(api, data_dir, profile)
    except Timeout:
        raise ClientError("已有客户端在检查插件更新，请稍后再试。") from None
    except httpx.HTTPError:
        raise ClientError("插件更新请求失败，请核对总控连接和登录状态。") from None
    except (BadZipFile, OSError, ValueError, RuntimeError, CompressionError):
        raise ClientError("插件签名、文件或安装目录校验失败，已保留当前版本。") from None
