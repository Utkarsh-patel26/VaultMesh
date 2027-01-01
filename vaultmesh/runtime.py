"""Runs the engine and its server on a private event loop thread, so a window toolkit can own the main one."""

import asyncio
import http.client
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .engine import Engine
    from .server import Server


class Runtime:
    def __init__(self, root: Path, demo: bool = False, port: int = 0):
        self.root, self.demo, self.want_port = root, demo, port
        self.loop = asyncio.new_event_loop()
        self.windowed = False  # the app with its window, not a server
        self.asked = False  # the owner quit it, not the system
        self._thread = threading.Thread(target=self._run, name="vaultmesh", daemon=True)
        self.engine: Engine | None = None
        self.server: Server | None = None
        self._started = None

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, coro, timeout: float | None = None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def begin(self) -> None:
        """Start without waiting, so a window can open meanwhile."""
        self._thread.start()
        self._started = asyncio.run_coroutine_threadsafe(self._start(), self.loop)

    def wait(self) -> None:
        self._started.result()

    def start(self) -> None:
        self.begin()
        self.wait()

    @property
    def up(self) -> bool:
        return bool(self._started and self._started.done() and not self._started.exception())

    async def _start(self) -> None:
        from .engine import Engine  # most of the time a start takes goes into loading these
        from .server import Server
        self.engine = Engine(self.root, self.demo)
        self.engine.windowed = self.windowed
        self.server = Server(self.engine)
        await self.server.start(self.want_port or self.engine.config["api_port"])
        self._note().write_text(json.dumps({"port": self.server.port, "ticket": self.server.ticket, "pid": os.getpid()}), "utf-8")
        await self.engine.start()

    async def _stop(self) -> None:
        await self.engine.stop()
        if self.server:
            await self.server.stop()

    def stop(self) -> None:
        try:
            if self.engine:
                self.call(self._stop(), 60)
        finally:
            self._note().unlink(missing_ok=True)
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(5)

    def _note(self) -> Path:
        return self.root / "running.json"


def ended(root: Path, pid: int, seconds: float) -> bool:
    """Wait for a program to be gone. Windows keeps its files locked until the very end. Elsewhere its note is enough, which goes
    last, and a number can stay taken by a program that ended when whoever started it does not look."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes, kernel.CloseHandle.argtypes = [wintypes.HANDLE, wintypes.DWORD], [wintypes.HANDLE]
        if not (handle := kernel.OpenProcess(0x100000, False, pid)):  # SYNCHRONIZE
            return True
        try:
            return kernel.WaitForSingleObject(handle, int(seconds * 1000)) == 0
        finally:
            kernel.CloseHandle(handle)
    end = time.monotonic() + seconds
    while (root / "running.json").exists():
        if time.monotonic() > end:
            return False
        time.sleep(0.25)
    return True


def leave(root: Path, seconds: float = 60) -> bool:
    """End the VaultMesh that uses this data folder, if there is one. Its window asks first when files are still uploading."""
    try:
        pid = json.loads((root / "running.json").read_text("utf-8"))["pid"]
    except (OSError, ValueError, KeyError):
        return not running(root, "autostart")  # nothing runs, or a version that does not tell its number
    return not running(root, "quit") or ended(root, pid, seconds)


def send(root: Path, source: Path, path: str) -> dict:
    """Hand a file to the VaultMesh that already runs with this data folder."""
    note = json.loads((root / "running.json").read_text("utf-8"))
    st = source.stat()
    with open(source, "rb") as f:
        web = http.client.HTTPConnection("127.0.0.1", note["port"], timeout=24 * 3600)
        try:
            web.request("PUT", "/api/file?" + urllib.parse.urlencode({"path": path, "mtime": st.st_mtime}), f,
                        {"Content-Length": str(st.st_size), "Cookie": f"vaultmesh_{note['port']}={note['ticket']}"})
            res = web.getresponse()
            out = json.loads(res.read() or b"{}")
        finally:
            web.close()
    if res.status != 200:
        raise OSError(out.get("error") or f"The running VaultMesh answered {res.status}.")
    return out


def running(root: Path, action: str = "show") -> bool:
    """True when another VaultMesh already uses this data folder. Asks it to do `action`."""
    try:
        note = json.loads((root / "running.json").read_text("utf-8"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{note['port']}/api/do/{action}", b"{}",
            {"Content-Type": "application/json", "Cookie": f"vaultmesh_{note['port']}={note['ticket']}"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except (OSError, ValueError, KeyError):
        return False
