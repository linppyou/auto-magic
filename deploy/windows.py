"""Windows x64 build entry point. Always run from the repository root."""

import argparse
import importlib.util
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

from client.branding import APP_USER_MODEL_ID
from client.reporting import origin
from client.updater.state import atomic_json
from client.workflows import bundle
from contracts.release import version_tuple
from deploy.cross.resources import verify_executable
from deploy.cross.resources import write as make_icon
from deploy.release import build

BASE = Path(__file__).resolve().parents[1]


def freeze(entry: Path, name: str, *options: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--windowed",
            "--icon",
            str(BASE / "build" / "AutoMagic.ico"),
            "--paths",
            str(BASE),
            "--specpath",
            str(BASE / "build"),
            "--name",
            name,
            *options,
            str(entry),
        ],
        cwd=BASE,
        check=True,
    )
    folder = BASE / "dist"
    if "--onedir" in options:
        folder /= name
    verify_executable(folder / f"{name}.exe", BASE / "build" / "AutoMagic.ico")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--keys", type=Path, required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--setup-url", help="Also build the first installer for this origin")
    parser.add_argument("--iscc", default="ISCC.exe", help="Inno Setup 6 compiler")
    args = parser.parse_args()
    if (
        sys.platform != "win32"
        or struct.calcsize("P") != 8
        or os.environ.get("PROCESSOR_ARCHITECTURE", "").upper() != "AMD64"
    ):
        parser.error("请使用 Windows x64 构建机与 64 位 Python")
    version_tuple(args.version)
    keys = args.keys.resolve()
    if not (keys / "root.json").is_file():
        parser.error("请先在受控环境初始化签名目录")
    if args.setup_url:
        origin(args.setup_url)
    staging, dist = BASE / "build", BASE / "dist"
    staging.mkdir(exist_ok=True)
    make_icon(staging)
    # The generated entry pins one version without modifying tracked source files.
    entry = staging / "desktop_entry.py"
    entry.write_text(
        "from client import version\n"
        f"version.APP_VERSION = {args.version!r}\n"
        "from client.__main__ import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    bundle.checked_bytes()
    barcode = importlib.util.find_spec("zxingcpp")
    if barcode is None or barcode.origin is None:
        raise RuntimeError("请安装客户端依赖 zxing-cpp。")
    barcode_libs = Path(barcode.origin).parent.parent / "zxing_cpp.libs"
    binaries = ["--add-binary", f"{barcode_libs};zxing_cpp.libs"] if barcode_libs.is_dir() else []
    # RapidOCR imports its main class and inference backend lazily. PyInstaller's
    # ONNX Runtime, NumPy, OpenCV and Shapely hooks collect the native libraries.
    freeze(
        entry,
        "AutoMagicApp",
        "--onedir",
        "--hidden-import=keyring.backends.Windows",
        "--hidden-import=rapidocr.main",
        "--hidden-import=rapidocr.inference_engine.onnxruntime.main",
        "--collect-data=rapidocr",
        "--recursive-copy-metadata=rapidocr",
        "--recursive-copy-metadata=onnxruntime",
        "--add-data",
        f"{bundle.archive_path()};client/workflows",
        "--collect-submodules=tuf",
        "--collect-submodules=securesystemslib",
        *binaries,
    )
    build(keys, dist / "AutoMagicApp", dist / "releases", args.version, args.revision, 90)
    if args.setup_url:
        helper = staging / "launcher_entry.py"
        helper.write_text(
            "from client.branding import register_windows_identity\n"
            "from client.updater.switch import main\n"
            "register_windows_identity()\n"
            "raise SystemExit(main())\n",
            encoding="utf-8",
        )
        freeze(
            helper,
            "AutoMagic",
            "--onefile",
            "--exclude-module=PySide6",
            "--collect-submodules=tuf",
            "--collect-submodules=securesystemslib",
        )
        shutil.copyfile(keys / "root.json", staging / "root.json")
        atomic_json(staging / "current.json", {"version": args.version})
        (staging / "server.txt").write_text(origin(args.setup_url), encoding="utf-8")
        subprocess.run(
            [
                args.iscc,
                f"/DAppVersion={args.version}",
                f"/DAppUserId={APP_USER_MODEL_ID}",
                str(BASE / "deploy" / "setup.iss"),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
