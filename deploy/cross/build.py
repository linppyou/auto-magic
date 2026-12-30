"""Cross-package the Windows x64 desktop and its private updater from repository root."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

from tuf.api.metadata import Metadata, Root

from client.branding import APP_USER_MODEL_ID
from client.reporting import origin
from client.workflows import bundle
from contracts.release import version_tuple
from deploy.cross.resources import verify_executable
from deploy.cross.resources import write as make_icon

BASE = Path(__file__).resolve().parents[2]
SOURCE = BASE / "deploy/cross"
WORK = BASE / "build/cross"
OUTPUT = BASE / "dist/cross"
TOOLS = WORK / "tools"
WHEELS = WORK / "runtime"
INSTALL = WORK / "install"
PYTHON_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
PYTHON_HASH = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"
NSIS_HASH = "fb902fdc6f21f2d0dee4f78d6a1350263901624217ed2ae591b94d107e665a38"
QT_LIBS = {"QtCore", "QtWidgets", "QtSvg", "QtGui"}
# OCR's wheels add these packages to the desktop runtime. The independent
# launcher/updater keeps the pre-OCR networking dependencies (including urllib3).
OCR_WHEEL_PREFIXES = (
    "_yaml",
    "charset_normalizer",
    "colorama",
    "colorlog",
    "cv2",
    "flatbuffers",
    "google",
    "numpy",
    "omegaconf",
    "onnxruntime",
    "opencv_python_headless",
    "packaging",
    "pil",
    "protobuf",
    "pyclipper",
    "pyyaml",
    "rapidocr",
    "requests",
    "shapely",
    "six",
    "tqdm",
    "yaml",
)
QT_FILES = {name + ".pyd" for name in QT_LIBS} | {name.replace("Qt", "Qt6") + ".dll" for name in QT_LIBS}
QT_FILES.update(
    {
        "__init__.py",
        "_config.py",
        "_git_pyside_version.py",
        "pyside6.abi3.dll",
        "plugins/platforms/qwindows.dll",
        "plugins/platforms/qoffscreen.dll",
        "plugins/imageformats/qico.dll",
        "plugins/imageformats/qjpeg.dll",
        "plugins/imageformats/qsvg.dll",
        "plugins/iconengines/qsvgicon.dll",
        "translations/qtbase_zh_CN.qm",
    }
)


def run(*args, **kwargs):
    subprocess.run(list(map(str, args)), check=True, cwd=BASE, **kwargs)


def digest(filename):
    with filename.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def obtain(url, filename, expected, *options):
    dest = WORK / filename
    if not dest.is_file() or digest(dest) != expected:
        run(
            "curl",
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--retry",
            "2",
            "--proto",
            "=https",
            *options,
            url,
            "-o",
            dest,
        )
    if digest(dest) != expected:
        raise ValueError(f"Integrity check failed for {filename}")


def prepare():
    WORK.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    obtain(PYTHON_URL, "python.zip", PYTHON_HASH)
    obtain(
        "https://www.gnu.org/licenses/lgpl-3.0.txt",
        "LGPL-3.0.txt",
        "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
    )
    obtain(
        "https://www.gnu.org/licenses/gpl-3.0.txt",
        "GPL-3.0.txt",
        "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
    )
    run("uv", "pip", "install", "--target", TOOLS, "ziglang==0.14.1", "pefile==2024.8.26")
    reqs = WORK / "client-requirements.txt"
    run(
        "uv",
        "export",
        "--no-dev",
        "--no-emit-project",
        "--frozen",
        "--extra",
        "client",
        "--format",
        "requirements-txt",
        "--output-file",
        reqs,
        stdout=subprocess.DEVNULL,
    )
    if WHEELS.exists():
        shutil.rmtree(WHEELS)
    run(
        "uv",
        "pip",
        "install",
        "--python-platform",
        "x86_64-pc-windows-msvc",
        "--python-version",
        "3.12",
        "--target",
        WHEELS,
        "--only-binary",
        ":all:",
        "--no-deps",
        "--require-hashes",
        "-r",
        reqs,
    )
    make_icon(WORK)
    run(
        TOOLS / "ziglang/zig",
        "cc",
        "-O2",
        "-s",
        "-target",
        "x86_64-windows-gnu",
        "-municode",
        "-Wl,--subsystem,windows",
        "-lshell32",
        "-luser32",
        SOURCE / "launcher.c",
        WORK / "AutoMagic.res",
        "-o",
        WORK / "launcher.exe",
        env=dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(WORK / "zigcache")),
    )


def copy(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def runtime(path: Path, version: str, *, gui: bool):
    path.mkdir(parents=True, exist_ok=True)
    with ZipFile(WORK / "python.zip") as archive:
        for name in archive.namelist():
            if not name.endswith((".exe", ".cat", "._pth")):
                archive.extract(name, path)
    (path / "python312._pth").write_text("python312.zip\n.\npure.zip\npackages\n", encoding="ascii")
    copy(SOURCE / "automagic_entry.py", path / "automagic_entry.py")
    for package in ("client", "contracts"):
        for src in (BASE / package).rglob("*.py"):
            rel = src.relative_to(BASE)
            if not gui and rel.parts[1] in (
                "hubstudio",
                "ui",
                "workflows",
                "tasks",
                "executor.py",
                "__main__.py",
            ):
                continue
            copy(src, path / rel)
    (path / "client/version.py").write_text(
        f'APP_VERSION = "{version}"\nUPDATER_VERSION = "1.0.0"\n', encoding="ascii"
    )
    for file in WHEELS.rglob("*"):
        if not file.is_file():
            continue
        rel = file.relative_to(WHEELS)
        directory = rel.parts[0]
        if directory in ("bin", ".lock") or "__pycache__" in rel.parts:
            continue
        if not gui and (
            directory.lower().startswith(OCR_WHEEL_PREFIXES)
            or directory.startswith(
                (
                    "pyside6_",
                    "shiboken6",
                    "PySide6",
                    "websocket",
                    "openpyxl",
                    "et_xmlfile",
                    "defusedxml",
                    "zxing",
                )
            )
        ):
            continue
        if directory == "PySide6" and rel.relative_to("PySide6").as_posix() not in QT_FILES:
            continue
        if directory == "shiboken6" and (
            len(rel.parts) != 2 or file.suffix not in (".py", ".pyd", ".dll")
        ):
            continue
        if directory.endswith(".dist-info") and file.name in {"RECORD", "REQUESTED", "INSTALLER"}:
            continue
        if file.suffix in (".pyi", ".pyc", ".exe") or "tests" in rel.parts:
            continue
        copy(file, path / "packages" / rel)
    # Keep native modules, entry points, CA data and licenses on disk. Bundling
    # import-only modules avoids hundreds of separate opens on a cold Windows start.
    # TUF and securesystemslib include namespace subpackages and resource
    # lookups. Keep their complete wheel trees as installed on disk.
    pure = {"httpx", "httpcore", "filelock", "h11", "idna", "anyio", "urllib3"}
    packages = path / "packages"
    with ZipFile(path / "pure.zip", "w") as pure_zip:
        for name in sorted(pure):
            package = packages / name
            if not (package / "__init__.py").is_file():
                continue
            if any(f.suffix in {".pyd", ".dll"} for f in package.rglob("*")):
                continue
            # zipimport requires directory entries for implicit namespaces.
            for subdir in sorted(package.rglob("*")):
                if subdir.is_dir():
                    pure_zip.write(subdir, subdir.relative_to(packages))
            for source in sorted(package.rglob("*.py")):
                compile(source.read_bytes(), source.name, "exec")
                pure_zip.write(source, source.relative_to(packages))
                source.unlink()
    if gui:
        (path / "client/workflows" / bundle.PACKAGE).write_bytes(bundle.checked_bytes())
        for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
            copy(WORK / name, path / name)
        copy(SOURCE / "NOTICES.txt", path / "NOTICES.txt")
        (path / "qt.conf").write_text(
            "[Paths]\nPrefix=packages/PySide6\nPlugins=plugins\n", encoding="utf8"
        )
    for name in ("AutoMagicApp.exe",) if gui else ("AutoMagic.exe", "Updater.exe"):
        copy(WORK / "launcher.exe", path / name)


def check_runtime(path: Path, gui: bool):
    import pefile

    required = [
        "python312.zip",
        "packages/tuf/api/metadata.py",
        "packages/securesystemslib/_internal/utils.py",
        "python312.dll",
        "python3.dll",
        "automagic_entry.py",
        "client/updater/switch.py",
        "contracts/release.py",
        "contracts/tasks.py",
        "packages/certifi/cacert.pem",
        "packages/cryptography/hazmat/bindings/_rust.pyd",
    ]
    if gui:
        required += [
            "packages/PySide6/plugins/platforms/qwindows.dll",
            "packages/PySide6/plugins/platforms/qoffscreen.dll",
            "packages/PySide6/plugins/imageformats/qjpeg.dll",
            "packages/PySide6/QtWidgets.pyd",
            "client/branding.py",
            "client/ui/controls.py",
            "client/ui/theme.py",
            "client/ui/environments.py",
            "client/ui/ads.py",
            "client/ads.py",
            "client/ads_api.py",
            "client/ads_inputs.py",
            "client/ads_license.py",
            "client/ads_license_barcode.py",
            "client/ads_license_front.py",
            "client/ads_license_ocr.py",
            "client/ads_state.py",
            "client/ads_flow.py",
            "client/ads_browser.py",
            "client/ads_log.py",
            "client/google_login.py",
            "client/google_otp.py",
            "client/ui/views.py",
            "client/ui/workflow.py",
            "client/ui/tasks.py",
            "client/executor.py",
            "client/tasks/dispatcher.py",
            "client/tasks/journal.py",
            "client/tasks/resources.py",
            "client/tasks/sheets.py",
            "client/workflows/transport.py",
            "client/workflows/plugin_update.py",
            "contracts/plugin_manifest.py",
            "contracts/plugin_release.py",
            "client/workflows/" + bundle.PACKAGE,
            # Loaded on demand, so a normal install self-test alone would miss these.
            "packages/openpyxl/reader/excel.py",
            "packages/openpyxl/writer/excel.py",
            "packages/et_xmlfile/xmlfile.py",
            "packages/defusedxml/ElementTree.py",
            "packages/websocket/__init__.py",
            "packages/win32ctypes/pywin32/win32cred.py",
            "packages/zxingcpp/zxingcpp.pyd",
            "packages/rapidocr/config.yaml",
            "packages/rapidocr/default_models.yaml",
            "packages/rapidocr/models/PP-OCRv6_det_small.onnx",
            "packages/rapidocr/models/PP-OCRv6_rec_small.onnx",
            "packages/rapidocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            "packages/rapidocr-3.10.1.dist-info/licenses/LICENSE",
            "packages/rapidocr-3.10.1.dist-info/licenses/MODEL_LICENSES.md",
            "packages/onnxruntime/capi/onnxruntime.dll",
            "packages/onnxruntime/capi/onnxruntime_pybind11_state.pyd",
            "packages/onnxruntime/capi/onnxruntime_providers_shared.dll",
            "packages/cv2/cv2.pyd",
        ]
    else:
        required += ["AutoMagic.exe", "Updater.exe"]
    for name in required:
        if not (path / name).is_file():
            raise ValueError(f"Missing {name}")
    imports = set()
    libraries = set()
    for file in path.rglob("*"):
        if not file.is_file() or file.relative_to(path).parts[0] == "versions":
            continue
        if file.suffix in {
            ".db",
            ".sqlite",
            ".key",
            ".p12",
            ".pfx",
            ".log",
            ".exe.config",
        } or file.name.startswith(".env"):
            raise ValueError(f"Unwanted data: {file.name}")
        if file.suffix == ".py":
            compile(file.read_bytes(), file.name, "exec")
        if file.suffix not in (".exe", ".pyd", ".dll"):
            continue
        if file.suffix == ".exe":
            verify_executable(file, WORK / "AutoMagic.ico")
        with pefile.PE(str(file), fast_load=True) as pe:
            if pe.FILE_HEADER.Machine != 0x8664 or (
                file.suffix == ".exe" and pe.OPTIONAL_HEADER.Subsystem != 2
            ):
                raise ValueError(f"Wrong runtime architecture: {file.name}")
            pe.parse_data_directories(directories=[1])
            imports.update(
                i.dll.decode("ascii").lower() for i in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])
            )
        libraries.add(file.name.lower())
    must_bundle = (
        "qt6",
        "python",
        "pyside",
        "shiboken",
        "vcruntime",
        "msvcp",
        "libssl",
        "libcrypto",
        "libffi",
        "sqlite",
        "onnxruntime",
        "geos",
        "scipy_openblas",
    )
    missing = {name for name in imports - libraries if name.startswith(must_bundle)}
    if missing:
        raise ValueError(f"Missing private DLL imports: {missing}")


def stage(root, version, server):
    version_tuple(version)
    address = origin(server)
    public = Metadata.from_bytes(root.read_bytes())
    if (
        not isinstance(public.signed, Root)
        or public.signed.is_expired()
        or b'"private"' in root.read_bytes()
    ):
        raise ValueError("Expected valid public TUF root")
    public.signed.verify_delegate("root", public.signed_bytes, public.signatures)
    if INSTALL.exists():
        shutil.rmtree(INSTALL)
    sys.path.insert(0, str(TOOLS))
    app = INSTALL / "versions" / version
    runtime(app, version, gui=True)
    runtime(INSTALL, version, gui=False)
    check_runtime(app, True)
    check_runtime(INSTALL, False)
    copy(root, INSTALL / "root.json")
    (INSTALL / "current.json").write_text('{"version":"' + version + '"}', encoding="utf8")
    (INSTALL / "server.txt").write_text(address, encoding="utf8")
    print(f"Ready: {app}")


def package(version):
    (WORK / "remove-runtime.nsh").write_text(
        "".join(f'Delete "$INSTDIR\\{f.name}"\n' for f in sorted(INSTALL.iterdir()) if f.is_file()),
        encoding="ascii",
    )
    command = shutil.which("makensis")
    env = os.environ.copy()
    if not command:
        if sys.platform != "darwin" or os.uname().machine != "arm64":
            raise RuntimeError("Install makensis on this host first")
        obtain(
            f"https://ghcr.io/v2/homebrew/core/makensis/blobs/sha256:{NSIS_HASH}",
            "nsis.tar.gz",
            NSIS_HASH,
            "-H",
            "Authorization: Bearer QQ==",
        )
        run("tar", "-xzf", WORK / "nsis.tar.gz", "-C", WORK)
        prefix = WORK / "makensis/3.13"
        command = prefix / "bin/makensis"
        env["NSISDIR"] = str(prefix / "share/nsis")
    run(
        command,
        "-V2",
        f"-DWORK={WORK}",
        f"-DOUTPUT={OUTPUT}",
        f"-DVERSION={version}",
        f"-DAPPID={APP_USER_MODEL_ID}",
        SOURCE / "setup.nsi",
        env=env,
    )
    installer = OUTPUT / "AutoMagic_Setup.exe"
    verify_executable(installer, WORK / "AutoMagic.ico")
    sha = digest(installer)
    (OUTPUT / "AutoMagic_Setup.exe.sha256").write_text(f"{sha}  {installer.name}\n", encoding="ascii")
    print(f"{installer}   {installer.stat().st_size} bytes   {sha}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--stage-only", action="store_true")
    options = parser.parse_args()
    prepare()
    stage(options.root, options.version, options.server)
    if not options.stage_only:
        package(options.version)


if __name__ == "__main__":
    main()
