"""Helper programs: rclone (downloaded and checksum-verified) and WinFsp (installed through winget)."""

import asyncio
import functools
import hashlib
import io
import os
import platform
import re
import shutil
import sys
import time
import zipfile
from ctypes.util import find_library
from pathlib import Path

import aiohttp

from . import config

RCLONE = "https://downloads.rclone.org"
EXE = "rclone.exe" if sys.platform == "win32" else "rclone"


def rclone_path(root: Path) -> Path | None:
    for own in (root / "bin" / EXE, config.home() / "bin" / EXE):
        if own.exists():
            return own
    found = shutil.which("rclone")
    return Path(found) if found else None


def winfsp_installed() -> bool:
    if sys.platform != "win32":
        return not fuse_help()
    return any((Path(os.environ[v]) / "WinFsp/bin/winfsp-x64.dll").exists()
               for v in ("ProgramFiles(x86)", "ProgramFiles") if v in os.environ)


@functools.lru_cache
def _missing_fuse(_minute: int) -> str:
    if sys.platform == "darwin":
        libs = ("libfuse.2.dylib", "libfuse3.dylib", "libosxfuse.2.dylib", "libfuse-t.dylib")
        if not any((Path("/usr/local/lib") / x).exists() for x in libs):
            return "Install macFUSE from macfuse.github.io, or FUSE-T from fuse-t.org, then start VaultMesh again."
    elif not (find_library("fuse3") or find_library("fuse")) or not (shutil.which("fusermount3") or shutil.which("fusermount")):
        return "FUSE is missing. Install the package fuse3, for example with: sudo apt install fuse3"
    elif not os.path.exists("/dev/fuse"):
        return "This system does not offer /dev/fuse. In a container, start it with --device /dev/fuse --cap-add SYS_ADMIN."
    return ""


def fuse_help() -> str:
    """What to do before a drive can be mounted, outside Windows. Empty when nothing is missing."""
    return "" if sys.platform == "win32" else _missing_fuse(int(time.monotonic() // 5))  # looking takes a while


async def fetch_rclone(root: Path, report=lambda text: None) -> Path:
    system = {"win32": "windows", "darwin": "osx"}.get(sys.platform, "linux")
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    async with aiohttp.ClientSession(raise_for_status=True) as web:
        async with web.get(f"{RCLONE}/version.txt") as r:
            m = re.search(r"v\d+\.\d+\.\d+", await r.text())
        if not m:
            raise OSError("rclone.org did not report a version.")
        name = f"rclone-{m[0]}-{system}-{arch}.zip"
        report(f"Downloading {name}")
        async with web.get(f"{RCLONE}/{m[0]}/SHA256SUMS") as r:
            sums = dict(reversed(line.split()) for line in (await r.text()).splitlines() if re.match(r"^[0-9a-f]{64}\s", line))
        async with web.get(f"{RCLONE}/{m[0]}/{name}", timeout=aiohttp.ClientTimeout(total=900)) as r:
            data = await r.read()
    if hashlib.sha256(data).hexdigest() != sums.get(name):
        raise OSError("The rclone download does not match its published checksum. Nothing was installed.")
    out = root / "bin" / EXE
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        inner = next(n for n in z.namelist() if n.endswith("/" + EXE))
        tmp = out.with_suffix(".tmp")
        tmp.write_bytes(z.read(inner))
    if sys.platform != "win32":
        tmp.chmod(0o755)
    tmp.replace(out)
    return out


async def install_winfsp() -> None:
    """Windows shows its own permission prompt."""
    if not (winget := shutil.which("winget")):
        raise OSError("winget is not available. Install WinFsp from winfsp.dev instead.")
    p = await asyncio.create_subprocess_exec(
        winget, "install", "--id", "WinFsp.WinFsp", "-e", "--accept-source-agreements", "--accept-package-agreements",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, creationflags=0x08000000)
    out, _ = await p.communicate()
    if not winfsp_installed():
        last = out.decode(errors="replace").strip().splitlines()[-1:] or [""]
        raise OSError(f"WinFsp was not installed. {last[0]}")
