"""Read-only, public distribution of the Windows bootstrap installer."""

import hashlib
import json
import os
import re
import stat
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from contracts.release import version_tuple

router = APIRouter(prefix="/downloads/client")
FILENAME = "AutoMagic_Setup.exe"
FILE_URL = "/api/v1/downloads/client/file"
UNAVAILABLE = "客户端安装包暂不可用"


def fingerprint(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=8)
def installer_sha256(path: Path, identity: tuple[int, ...]) -> str:
    # Cache only immutable file identities. Replacing or editing a build forces a new digest.
    with path.open("rb") as stream:
        if fingerprint(os.fstat(stream.fileno())) != identity or stream.read(2) != b"MZ":
            raise ValueError
        stream.seek(0)
        result = hashlib.file_digest(stream, "sha256").hexdigest()
        if fingerprint(os.fstat(stream.fileno())) != identity:
            raise ValueError
        return result


def manifest(pairs: list[tuple]) -> dict:
    values = dict(pairs)
    if len(pairs) != 2 or set(values) != {"version", "sha256"}:
        raise ValueError
    version_tuple(values["version"])
    if not isinstance(values["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", values["sha256"]):
        raise ValueError
    return values


def current_installer(directory: Path) -> tuple[dict, Path, os.stat_result]:
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode) or directory.is_junction():
            raise ValueError
        pointer = directory / "current.json"
        pointer_stat = pointer.lstat()
        if not stat.S_ISREG(pointer_stat.st_mode) or pointer_stat.st_size > 1024:
            raise ValueError
        with pointer.open("rb") as stream:
            if fingerprint(os.fstat(stream.fileno())) != fingerprint(pointer_stat):
                raise ValueError
            metadata = json.loads(stream.read(1025), object_pairs_hook=manifest)
        if not isinstance(metadata, dict):
            raise ValueError
        path = directory / (metadata["sha256"] + ".exe")
        info = path.lstat()
        identity = fingerprint(info)
        if (
            installer_sha256(path, identity) != metadata["sha256"]
            or fingerprint(path.lstat()) != identity
        ):
            raise ValueError
        return metadata, path, info
    except (OSError, ValueError, RecursionError):
        raise HTTPException(404, UNAVAILABLE) from None


@router.get("")
def installer_info(request: Request):
    metadata, _, info = current_installer(request.app.state.settings.data_dir / "installers")
    return {**metadata, "filename": FILENAME, "size": info.st_size, "url": FILE_URL}


@router.get("/file")
@router.head("/file")
def installer_file(request: Request):
    metadata, path, info = current_installer(request.app.state.settings.data_dir / "installers")
    return FileResponse(
        path,
        filename=FILENAME,
        media_type="application/octet-stream",
        stat_result=info,
        headers={"ETag": f'"{metadata["sha256"]}"', "X-Content-Type-Options": "nosniff"},
    )
