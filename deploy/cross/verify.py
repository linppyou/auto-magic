"""Extract the installer with 7-Zip and compare each installed file with its staged original."""

import argparse
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from deploy.cross.build import INSTALL, OUTPUT, WORK, digest


def verify(command: str) -> None:
    installer = OUTPUT / "AutoMagic_Setup.exe"
    recorded = installer.with_suffix(".exe.sha256").read_text("ascii").split()[0]
    if digest(installer) != recorded:
        raise ValueError("Installer SHA-256 mismatch")
    with TemporaryDirectory(dir=WORK) as target:
        subprocess.run([command, "x", str(installer), f"-o{target}", "-y"], check=True)
        files = {p.relative_to(INSTALL) for p in INSTALL.rglob("*") if p.is_file()}
        extracted = Path(target)
        extras = {p.relative_to(extracted) for p in extracted.rglob("*") if p.is_file()} - files
        if any(p != Path("Uninstall.exe") and p.parts[0] != "$PLUGINSDIR" for p in extras):
            raise ValueError("Unexpected installer payload")
        for name in files:
            if digest(INSTALL / name) != digest(extracted / name):
                raise ValueError(f"Installed file mismatch: {name}")
        print(f"Verified {len(files)} installed files and setup SHA-256 {recorded}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sevenzip", default="7zz")
    verify(parser.parse_args().sevenzip)
