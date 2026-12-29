"""Shared verifier for the single-channel, full-package release contract."""

import json
import re
from pathlib import Path

_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("版本号应为三段整数，例如 1.2.0")
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def artifact_name(version: str) -> str:
    version_tuple(version)
    return f"AutoMagic-{version}-win-x64.zip"


def verify_bundle(metadata: bytes, package: Path | None, root: Path) -> dict:
    """Verify all TUF roles against a pre-provisioned root, never a downloaded key.

    The JSON envelope transports the original signed files as strings. Snapshot
    hashes cover their exact bytes. Only the verified targets role defines policy.
    The caller must also enforce monotonic revisions against its persisted state.
    """
    # Keep ordinary launcher startup and offline self-tests independent of signing libraries.
    from tuf.api.metadata import Metadata, Root, Snapshot, Targets, Timestamp

    try:
        if len(metadata) > 512 * 1024:
            raise ValueError
        envelope = json.loads(metadata)
        if set(envelope) != {"timestamp", "snapshot", "targets"}:
            raise ValueError
        trusted = Metadata.from_bytes(root.read_bytes())
        if not isinstance(trusted.signed, Root) or trusted.signed.is_expired():
            raise ValueError
        trusted.signed.verify_delegate("root", trusted.signed_bytes, trusted.signatures)
        roles = {}
        reference = None
        for role, kind in (
            ("timestamp", Timestamp),
            ("snapshot", Snapshot),
            ("targets", Targets),
        ):
            raw = envelope[role].encode("utf-8")
            if reference is not None:
                reference.verify_length_and_hashes(raw)
            doc = Metadata.from_bytes(raw)
            trusted.signed.verify_delegate(role, doc.signed_bytes, doc.signatures)
            payload = doc.signed
            if not isinstance(payload, kind) or payload.is_expired():
                raise ValueError
            if reference is not None and reference.version != payload.version:
                raise ValueError
            roles[role] = payload
            if role == "timestamp":
                reference = payload.snapshot_meta
            elif role == "snapshot":
                reference = payload.meta["targets.json"]
            if not reference.hashes or "sha256" not in reference.hashes or not reference.length:
                raise ValueError

        (target,) = roles["targets"].targets.values()
        policy = target.custom
        if set(policy) != {
            "version",
            "min_updater",
            "channel",
            "platform",
            "arch",
            "revision",
            "db_schema",
        }:
            raise ValueError
        if (policy["platform"], policy["arch"], policy["channel"]) != (
            "windows",
            "x64",
            "stable",
        ):
            raise ValueError
        number = policy["revision"]
        if (
            type(number) is not int
            or not 0 < number < 2**63
            or any(role.version != number for role in roles.values())
        ):
            raise ValueError
        if policy["db_schema"] != 1 or target.path != artifact_name(policy["version"]):
            raise ValueError
        version_tuple(policy["min_updater"])
        if not 0 < target.length <= 1024**3 or not re.fullmatch("[a-f0-9]{64}", target.hashes["sha256"]):
            raise ValueError
        if package is not None:
            with package.open("rb") as stream:
                target.verify_length_and_hashes(stream)
        return dict(
            policy,
            artifact_id=target.path,
            size=target.length,
            sha256=target.hashes["sha256"],
        )
    except Exception as exc:
        # Do not include paths or arbitrary content from the uploaded envelope.
        raise ValueError("签名、有效期、版本策略或更新包校验失败") from exc
