"""Offline TUF root creation and signing. No signing keys on the API host."""

import argparse
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from cryptography.hazmat.primitives.serialization import load_pem_private_key
from securesystemslib.signer import CryptoSigner
from tuf.api.metadata import (
    Metadata,
    MetaFile,
    Root,
    Snapshot,
    TargetFile,
    Targets,
    Timestamp,
)

from contracts.archive import validate
from contracts.plugin_manifest import plugin_manifest
from contracts.plugin_release import (
    MAX_PACKAGE_BYTES,
    PLUGIN_ID,
    PROTOCOL,
    validate_plugin_archive,
    verify_plugin_bundle,
)
from contracts.plugin_release import artifact_name as plugin_artifact_name
from contracts.release import artifact_name, verify_bundle, version_tuple


def initialize(keys: Path) -> None:
    keys.mkdir(mode=0o700, parents=True, exist_ok=False)
    root = Metadata(Root(expires=datetime.now(UTC) + timedelta(days=365 * 5)))
    for role in ("root", "timestamp", "snapshot", "targets"):
        signer = CryptoSigner.generate_ed25519()
        with (keys / f"{role}.key").open("xb") as private:
            private_path = Path(private.name)
            private_path.chmod(0o600)
            private.write(signer.private_bytes)
        root.signed.add_key(signer.public_key, role)
        if role == "root":
            root_signer = signer
    root.sign(root_signer)
    (keys / "root.json").write_bytes(root.to_bytes())


def sign(
    keys: Path,
    package: Path,
    version: str,
    revision: int,
    min_updater: str = "1.0.0",
    days: int = 90,
) -> bytes:
    version_tuple(min_updater)
    with package.open("rb") as src:
        target = TargetFile.from_data(artifact_name(version), src, ["sha256"])
    target.unrecognized_fields["custom"] = {
        "channel": "stable",
        "platform": "windows",
        "arch": "x64",
        "version": version,
        "min_updater": min_updater,
        "revision": revision,
        "db_schema": 1,
    }
    encoded = _sign_target(keys, target, revision, days)
    verify_bundle(encoded, package, keys / "root.json")
    return encoded


def _sign_target(keys: Path, target: TargetFile, revision: int, days: int) -> bytes:
    if type(revision) is not int or not 0 < revision < 2**63 or not 1 <= days <= 365:
        raise ValueError("修订号须为正数，有效期须为 1–365 天")
    expiry = datetime.now(UTC) + timedelta(days=days)
    bundle = {}

    def signed(payload):
        raw = (keys / f"{payload.type}.key").read_bytes()
        signer = CryptoSigner(load_pem_private_key(raw, password=None))
        meta = Metadata(payload)
        meta.sign(signer)
        data = meta.to_bytes()
        bundle[payload.type] = data.decode()
        return MetaFile.from_data(revision, data, ["sha256"])

    targets = signed(Targets(version=revision, expires=expiry, targets={target.path: target}))
    snapshot = signed(Snapshot(version=revision, expires=expiry, meta={"targets.json": targets}))
    signed(Timestamp(version=revision, expires=expiry, snapshot_meta=snapshot))
    return json.dumps(bundle, indent=2).encode()


def sign_plugin(
    keys: Path,
    package: Path,
    version: str,
    revision: int,
    min_client: str,
    max_client: str | None = None,
    *,
    protocol: int = PROTOCOL,
    days: int = 90,
) -> bytes:
    if not 0 < package.stat().st_size <= MAX_PACKAGE_BYTES:
        raise ValueError("插件包过大或为空")
    with ZipFile(package) as archive:
        validate_plugin_archive(archive)
        plugin_manifest(archive, version)
    with package.open("rb") as stream:
        target = TargetFile.from_data(plugin_artifact_name(version), stream, ["sha256"])
    target.unrecognized_fields["custom"] = {
        "plugin": PLUGIN_ID,
        "version": version,
        "revision": revision,
        "protocol": protocol,
        "min_client": min_client,
        "max_client": max_client,
    }
    encoded = _sign_target(keys, target, revision, days)
    verify_plugin_bundle(encoded, package, keys / "root.json")
    return encoded


def build_plugin(
    keys: Path,
    archive: Path,
    output: Path,
    version: str,
    revision: int,
    min_client: str,
    max_client: str | None,
    protocol: int,
    days: int,
) -> None:
    package = output / plugin_artifact_name(version)
    if not 0 < archive.stat().st_size <= MAX_PACKAGE_BYTES:
        raise ValueError("插件包过大或为空")
    output.mkdir(parents=True, exist_ok=True)
    manifest = package.with_suffix(".json")
    with package.open("xb") as stream:
        try:
            with archive.open("rb") as source:
                shutil.copyfileobj(source, stream)
            stream.flush()
            signed = sign_plugin(
                keys, package, version, revision, min_client, max_client, protocol=protocol, days=days
            )
            with manifest.open("xb") as metadata:
                try:
                    metadata.write(signed)
                    metadata.flush()
                except OSError:
                    metadata.close()
                    manifest.unlink(missing_ok=True)
                    raise
        except BaseException:
            stream.close()
            package.unlink(missing_ok=True)
            raise
    print(package, manifest, sep="\n")


def build(keys: Path, app: Path, output: Path, version: str, revision: int, days: int) -> None:
    if not (app / "AutoMagicApp.exe").is_file():
        raise ValueError("需要 PyInstaller 产出的 AutoMagicApp 目录")
    package = output / artifact_name(version)
    if keys.resolve().is_relative_to(app.resolve()):
        raise ValueError("签名材料必须存放在应用目录之外")
    if output.resolve().is_relative_to(app.resolve()):
        raise ValueError("输出目录不能位于程序目录内")
    output.mkdir(parents=True, exist_ok=True)
    # Never leave a half-signed artifact behind after a rejected input or disk error.
    manifest = package.with_suffix(".json")
    with package.open("xb") as stream:
        try:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                for path in sorted(app.rglob("*")):
                    name = path.name.lower()
                    if (
                        path.is_symlink()
                        or path.is_junction()
                        or name.startswith(".env")
                        or name in {"current.json", "server.txt", "root.json"}
                        or path.suffix.lower() in {".key", ".pfx", ".p12", ".db", ".sqlite", ".sqlite3"}
                    ):
                        raise ValueError("程序目录不允许包含链接、凭据或用户数据")
                    if path.is_file():
                        archive.write(path, path.relative_to(app))
            stream.flush()
            with ZipFile(package) as archive:
                validate(archive)
            signed = sign(keys, package, version, revision, days=days)
            with manifest.open("xb") as metadata:
                try:
                    metadata.write(signed)
                    metadata.flush()
                except OSError:
                    metadata.close()
                    manifest.unlink(missing_ok=True)
                    raise
        except BaseException:
            stream.close()
            package.unlink(missing_ok=True)
            raise
    print(package, package.with_suffix(".json"), sep="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keys", type=Path, required=True)
    commands = parser.add_subparsers(dest="job", required=True)
    commands.add_parser("init")
    release = commands.add_parser("build")
    release.add_argument("--app", type=Path, required=True)
    release.add_argument("--output", type=Path, default=Path("dist/releases"))
    release.add_argument("--version", required=True)
    release.add_argument("--revision", type=int, required=True)
    release.add_argument("--days", type=int, default=90)
    plugin = commands.add_parser("build-plugin")
    plugin.add_argument("--package", type=Path, required=True)
    plugin.add_argument("--output", type=Path, default=Path("dist/plugins/automa"))
    plugin.add_argument("--version", required=True)
    plugin.add_argument("--revision", type=int, required=True)
    plugin.add_argument("--min-client", required=True)
    plugin.add_argument("--max-client")
    plugin.add_argument("--protocol", type=int, default=PROTOCOL)
    plugin.add_argument("--days", type=int, default=90)
    args = parser.parse_args()
    if args.job == "init":
        initialize(args.keys)
        print("请仅将此公开信任根部署到服务端和安装器", args.keys / "root.json")
    elif args.job == "build-plugin":
        build_plugin(
            args.keys,
            args.package,
            args.output,
            args.version,
            args.revision,
            args.min_client,
            args.max_client,
            args.protocol,
            args.days,
        )
    else:
        build(args.keys, args.app, args.output, args.version, args.revision, args.days)


if __name__ == "__main__":
    main()
