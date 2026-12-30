"""Build a standalone, non-published Windows desktop preview with an isolated data directory."""

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from client.version import APP_VERSION
from deploy.cross import build

LAUNCH = (
    '@echo off\r\nsetlocal\r\nset "AM_CLIENT_DIR=%LOCALAPPDATA%\\AutoMagic-{variant}Preview"\r\n'
    'start "" "%~dp0app\\AutoMagicApp.exe" --preview\r\n'
)


def package(output: Path, *, batch: bool = False, ads: bool = False):
    variant = "Ads" if ads else "Batch" if batch else "Workflow"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build.WORK) as directory:
        app = Path(directory) / "app"
        build.runtime(app, APP_VERSION, gui=True)
        build.check_runtime(app, True)
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("Start.cmd", LAUNCH.format(variant=variant))
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(directory))
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(".zip.sha256").write_text(f"{digest}  {output.name}\n", encoding="ascii")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument("--batch", action="store_true", help="构建使用独立数据目录的批量任务试用包")
    variants.add_argument("--ads", action="store_true", help="构建使用独立数据目录的 Ads 试用包")
    options = parser.parse_args()
    build.prepare()
    sys.path.insert(0, str(build.TOOLS))
    name = "Ads" if options.ads else "Batch" if options.batch else "Workflow"
    package(
        build.BASE / f"dist/automa/AutoMagic-{name}-Windows-x64.zip",
        batch=options.batch,
        ads=options.ads,
    )
