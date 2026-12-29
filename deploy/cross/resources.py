"""Build Windows icon resources from the exact artwork used by the desktop."""

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice

from client.branding import ICON_SIZES, icon_image


def _entry(kind, index, body):
    # MS resource header with integer type and name; DWORD-aligned payload.
    header = struct.pack("<IIHHHHIHHII", len(body), 32, 0xFFFF, kind, 0xFFFF, index, 0, 0x30, 0, 0, 0)
    return header + body + bytes(-len(body) % 4)


def write(folder: Path):
    sizes = ICON_SIZES
    group = directory = struct.pack("<HHH", 0, 1, len(sizes))
    pixels = b""
    resources = _entry(0, 0, b"")
    for idx, size in enumerate(sizes, 1):
        image = icon_image(size)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise RuntimeError("cannot render launcher icon")
        png = bytes(buffer.data())
        entry = struct.pack("<BBBBHHI", size % 256, size % 256, 0, 0, 1, 32, len(png))
        directory += entry + struct.pack("<I", 6 + len(sizes) * 16 + len(pixels))
        group += entry + struct.pack("<H", idx)
        pixels += png
        resources += _entry(3, idx, png)
    (folder / "AutoMagic.ico").write_bytes(directory + pixels)
    (folder / "AutoMagic.res").write_bytes(resources + _entry(14, 1, group))


def verify_executable(program: Path, icon: Path) -> None:
    """Check actual shell icon group and pixels after the executable is linked."""
    import pefile

    directory = icon.read_bytes()
    _, _, count = struct.unpack_from("<HHH", directory)
    expected = {}
    for i in range(count):
        width, height, _, _, _, _, size, offset = struct.unpack_from("<BBBBHHII", directory, 6 + i * 16)
        expected[(width, height)] = directory[offset : offset + size]
    with pefile.PE(str(program), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        resources = {}
        for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if kind.id in (3, 14):  # RT_ICON, RT_GROUP_ICON
                frames = resources[kind.id] = {}
                for item in kind.directory.entries:
                    data = item.directory.entries[0].data.struct
                    frames[item.id] = pe.get_data(data.OffsetToData, data.Size)
    group = next(iter(resources[14].values()))  # shell icon index 0
    actual = {}
    for width, height, _, _, _, _, _, index in struct.iter_unpack("<BBBBHHIH", group[6:]):
        actual[(width, height)] = resources[3][index]
    if count != len(ICON_SIZES) or actual != expected:
        raise ValueError(f"{program.name} does not contain the application icon")
