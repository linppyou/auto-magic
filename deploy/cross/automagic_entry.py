"""Imported only by the three Windows GUI executables."""

import os
import sys
from pathlib import Path


def run():
    program = Path(sys.executable).resolve()
    sys.frozen = True
    sys.argv[0] = str(program)
    if program.name.lower() == "automagic.exe" and "--apply" not in sys.argv:
        # Let the GUI own the single-instance lock on a normal launch. Recovery
        # still goes through the fixed updater before starting any application.
        import json
        import re

        data = Path(os.getenv("AM_CLIENT_DIR") or Path(os.environ["LOCALAPPDATA"]) / "AutoMagic")
        if not (data / "updates" / "switch.json").exists():
            version = json.loads((program.parent / "current.json").read_text("utf-8"))["version"]
            if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}", version):
                return 2
            target = program.parent / "versions" / version / "AutoMagicApp.exe"
            os.startfile(target, cwd=str(target.parent))
            return 0
    if program.name.lower() in {"automagic.exe", "updater.exe"}:
        from client.branding import register_windows_identity
        from client.updater.switch import main

        register_windows_identity()
        return main()
    if program.name.lower() != "automagicapp.exe":
        return 2
    qt = program.parent / "packages" / "PySide6"
    dll_path = os.add_dll_directory(str(qt))
    try:
        os.environ["QT_PLUGIN_PATH"] = str(qt / "plugins")
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(qt / "plugins" / "platforms")
        from client.__main__ import main

        if "--install-test" in sys.argv:
            from tempfile import TemporaryDirectory

            from keyring.backends.Windows import WinVaultKeyring

            from client import storage

            # Import the native backend without opening or modifying any credentials.
            if WinVaultKeyring.priority <= 0:
                return 3
            with TemporaryDirectory() as folder:
                os.environ["AM_CLIENT_DIR"] = folder
                storage.initialize(Path(folder))
                sys.argv = [str(program), "--self-test"]
                return main()
        return main()
    finally:
        dll_path.close()
