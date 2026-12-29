"""Install a verified Windows bootstrap binary and atomically publish its pointer."""

import argparse
import hashlib
import os
import shlex
import subprocess
from pathlib import Path

from contracts.release import version_tuple

# The remote interpreter only sees the installer via stdin, never signing keys.
RECEIVE = r"""
import fcntl, hashlib, json, os, pathlib, struct, sys, tempfile
dest = pathlib.Path('/opt/auto-magic/data/installers')
version, digest, expected_size = sys.argv[1:]
pointer = dest / 'current.json'
with (dest / '.publish.lock').open('a') as lock, tempfile.TemporaryDirectory(dir=dest) as folder:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if pointer.is_file():
        prior = json.loads(pointer.read_text())
        if (tuple(map(int,version.split('.'))) <= tuple(map(int,prior['version'].split('.')))
                and (version != prior['version'] or digest != prior['sha256'])):
            raise SystemExit('Version already published or newer installer active')
    temp = pathlib.Path(folder) / 'setup'
    h = hashlib.sha256()
    with temp.open('wb') as out:
        while chunk := sys.stdin.buffer.read(1024*1024):
            h.update(chunk)
            out.write(chunk)
        out.flush()
        os.fsync(out.fileno())
    if h.hexdigest() != digest or temp.stat().st_size != int(expected_size):
        raise SystemExit('Upload hash or length mismatch')
    with temp.open('rb') as f:
        if f.read(2) != b'MZ':
            raise SystemExit('Invalid installer')
        f.seek(60)
        f.seek(struct.unpack('<I', f.read(4))[0])
        if f.read(4) != b'PE\0\0':
            raise SystemExit('Invalid PE signature')
    temp.chmod(0o444)
    temp.replace(dest / (digest + '.exe'))
    meta = pathlib.Path(folder) / 'manifest'
    with meta.open('w') as f:
        json.dump({'version':version,'sha256':digest},f)
        f.flush()
        os.fsync(f.fileno())
    meta.chmod(0o444)
    meta.replace(pointer)
    print('installer', version, digest, expected_size)
"""


def publish(path: Path, version: str):
    version_tuple(version)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        size = os.fstat(stream.fileno()).st_size
        stream.seek(0)
        wrapper = os.getenv("AM_SSH_WRAPPER", str(Path.home() / ".config/auto-magic/ssh-prod"))
        command = shlex.join(["python3", "-c", RECEIVE, version, digest, str(size)])
        subprocess.run([wrapper, command], check=True, stdin=stream)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    publish(args.installer, args.version)
