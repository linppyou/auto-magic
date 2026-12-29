"""Full Windows application ZIP validation, without extracting user uploads."""

import stat
from pathlib import PureWindowsPath
from zipfile import ZipFile


def validate(archive: ZipFile) -> int:
    entries = archive.infolist()
    size = sum(item.file_size for item in entries)
    if len(entries) > 30_000 or size > 4 * 1024**3:
        raise ValueError("更新包过大")
    seen = set()
    for item in entries:
        path = PureWindowsPath(item.filename)
        if (
            not path.parts
            or path.anchor
            or "\\" in item.filename
            or item.filename.rstrip("/") != path.as_posix()
            or any(
                p in (".", "..")
                or p.endswith((" ", "."))
                or PureWindowsPath(p).is_reserved()
                or any(c in '<>:"|?*' or ord(c) < 32 for c in p)
                for p in path.parts
            )
            or stat.S_ISLNK(item.external_attr >> 16)
            or path in seen
            or item.flag_bits & 1
        ):
            raise ValueError("更新包路径或格式无效")
        seen.add(path)
    if not any(item.filename == "AutoMagicApp.exe" and item.file_size > 0 for item in entries):
        raise ValueError("更新包缺少主程序")
    return size
