"""Helper programs: rclone (downloaded and checksum-verified) and WinFsp (installed through winget)."""

import asyncio
import hashlib
import io
import os
import platform
import re
import shutil
import sys
import zipfile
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
        return True
    return any((Path(os.environ[v]) / "WinFsp/bin/winfsp-x64.dll").exists()
               for v in ("ProgramFiles(x86)", "ProgramFiles") if v in os.environ)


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
