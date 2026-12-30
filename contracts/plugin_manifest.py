"""The browser identity and entry points required by the Automa bridge."""

import base64
import hashlib
import json
import re
from zipfile import ZipFile

from .release import version_tuple

EXTENSION_ID = "bhfeckjpiklohfnjbafnkpncpkoilajc"
BRIDGE_PAGE = "auto-magic.html"
WORKER_SCRIPT = "background.bundle.js"
_ENTRY_POINTS = (BRIDGE_PAGE, WORKER_SCRIPT, "ads-bridge.js")


def plugin_manifest(archive: ZipFile, version: str) -> str:
    """Verify the signed package's local browser identity and return its runtime version."""
    version_tuple(version)
    try:
        entry = archive.getinfo("manifest.json")
        if not 0 < entry.file_size <= 64 * 1024:
            raise ValueError
        manifest = json.loads(archive.read(entry))
        if not isinstance(manifest, dict) or manifest.get("manifest_version") != 3:
            raise ValueError
        key = base64.b64decode(manifest["key"], validate=True)
        extension_id = (
            hashlib.sha256(key)
            .hexdigest()[:32]
            .translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
        )
        browser_version = manifest["version"]
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){0,3}", browser_version):
            raise ValueError
        parts = tuple(map(int, browser_version.split(".")))
        version_name = f"{browser_version} / Auto Magic {version}"
        if (
            not any(parts)
            or max(parts) > 65535
            or manifest["version_name"] != version_name
            or extension_id != EXTENSION_ID
            or manifest["background"]["service_worker"] != WORKER_SCRIPT
            or any(archive.getinfo(name).file_size == 0 for name in _ENTRY_POINTS)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError("浏览器插件身份、版本或执行入口不匹配") from exc
    return version_name
