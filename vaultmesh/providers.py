"""Where files are stored, when it is not Telegram: a folder or network disk, anything rclone reaches (S3, MinIO, SFTP, Google
Drive, OneDrive, Dropbox, WebDAV and more), or a plugin.

A plugin is a function `make(root: Path, options: dict)`, plain or async, that returns a Carrier. It is found as an entry point in
the group "vaultmesh.carriers", or as `make` in a file `plugins/<name>.py` in the data folder. Plugins run with every right this
program has, so install only those you trust."""

import asyncio
import importlib.metadata
import importlib.util
import inspect
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

import aiohttp

from . import tools
from .carrier.folder import Folder
from .carrier.store import StoreCarrier
from .carrier.webdav import WebDAV

GROUP = "vaultmesh.carriers"
WINDOWS = sys.platform == "win32"
BUILT_IN = {"folder": "A folder or network disk", "rclone": "An rclone remote"}


def _plugins(root: Path) -> dict[str, object]:
    out: dict[str, object] = {}
    for ep in importlib.metadata.entry_points(group=GROUP):
        out[ep.name] = ep.load
    folder = root / "plugins"
    for f in sorted(folder.glob("*.py")) if folder.is_dir() else ():
        def load(f=f):
            spec = importlib.util.spec_from_file_location(f"vaultmesh_plugin_{f.stem}", f)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.make
        out[f.stem] = load
    return {k: v for k, v in out.items() if k not in BUILT_IN}


def names(root: Path) -> list[dict]:
    return [{"name": k, "label": v} for k, v in BUILT_IN.items()] + [{"name": k, "label": f"Plugin: {k}"} for k in _plugins(root)]


async def make(root: Path, name: str, options: dict):
    if name == "folder":
        where = Path(str(options.get("path", ""))).expanduser()
        if not where.is_absolute():
            raise ValueError("Give the full path of a folder.")
        if where.resolve() == root.resolve() or root.resolve() in where.resolve().parents:
            raise ValueError("Choose a folder outside VaultMesh's own data folder.")
        c = await asyncio.to_thread(lambda: StoreCarrier(Folder(where / "blobs"), where / "catalogue.db"))
        await c.recover()
        return c
    if name == "rclone":
        return await RcloneCarrier.start(root, str(options.get("remote", "")))
    load = _plugins(root).get(name)
    if load is None:
        raise ValueError(f"There is no storage named {name}.")
    try:
        out = (await asyncio.to_thread(load))(root, options)
        out = await out if inspect.isawaitable(out) else out
    except Exception as e:
        raise ValueError(f"The plugin {name} failed: {type(e).__name__}: {e}") from e
    if lacking := [m for m in ("put", "block", "delete", "forward", "exists", "chats", "create", "rename", "media", "snapshots", "pin", "devices", "close") if not hasattr(out, m)]:
        raise ValueError(f"The plugin {name} lacks: {', '.join(lacking)}.")
    return out


class RcloneCarrier(StoreCarrier):
    """Runs `rclone serve webdav` on this computer for as long as it is open. rclone keeps the credentials."""

    @classmethod
    async def start(cls, root: Path, remote: str):
        if not re.match(r"^[A-Za-z0-9_][\w .-]*:", remote):
            raise ValueError("Give a remote from your rclone configuration and a folder, like mybucket:vaultmesh.")
        if not (exe := tools.rclone_path(root)):
            raise ValueError("rclone is missing. Get it from the Drive panel, or run: vaultmesh setup")
        from .drive import _free_port, _tie_to_us
        port, user, word = _free_port(), "vaultmesh", secrets.token_urlsafe(24)
        proc = await asyncio.create_subprocess_exec(
            str(exe), "serve", "webdav", remote, "--addr", f"127.0.0.1:{port}", "--vfs-cache-mode=off", "--log-level=ERROR",
            env={**os.environ, "RCLONE_USER": user, "RCLONE_PASS": word}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
        job = _tie_to_us(proc.pid) if WINDOWS else None
        client = aiohttp.ClientSession(headers={"Authorization": aiohttp.encode_basic_auth(user, word)},
                                       timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=300))
        blobs = WebDAV(client, f"http://127.0.0.1:{port}/")
        try:
            for _ in range(150):
                if proc.returncode is not None:
                    raise OSError("rclone could not open that remote. " + (await proc.stderr.read()).decode(errors="replace")[-300:].strip())
                try:
                    await blobs.list()
                    break
                except OSError:
                    await asyncio.sleep(0.2)
            else:
                raise OSError("rclone did not answer. Check the remote with: rclone lsd " + remote)
            c = cls(blobs, root / f"catalogue-{re.sub(r'[^A-Za-z0-9]+', '_', remote)}.db")
            await c.recover()
        except BaseException:
            await client.close()
            if proc.returncode is None:
                proc.kill()
            raise
        c._proc, c._client, c._job = proc, client, job
        return c

    async def close(self) -> None:
        await self._client.close()
        if self._proc.returncode is None:
            self._proc.kill()
            await self._proc.wait()
