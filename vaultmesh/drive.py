"""Mounts the drive letter (WinFsp) or folder (FUSE). Two ways, chosen in Settings: straight to Telegram through
`mount.py`, or through rclone and the local WebDAV endpoint, which copies to disk first."""

import asyncio
import errno
import os
import secrets
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

import aiohttp

from . import tools
from .mount import Mount, detach

WINDOWS = sys.platform == "win32"
MOUNT_TIMEOUT = 120
QUIET = ("--vfs-cache-mode", "Serving remote control", "service rclone has been started", "symlinks not supported", "no hashes in common")

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class _JobLimits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("working_set", ctypes.c_size_t * 2),
                    ("processes", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    def _tie_to_us(pid: int) -> int:
        """If VaultMesh dies, Windows ends rclone too, so no dead drive letter stays behind."""
        job = _k32.CreateJobObjectW(None, None)
        limits = _JobLimits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _k32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        handle = _k32.OpenProcess(0x0101, False, pid)  # terminate, set quota
        _k32.AssignProcessToJobObject(job, handle)
        _k32.CloseHandle(handle)
        return job


def used_letters() -> set[str]:
    """Asks Windows for its table of drives. Never touches the drives: we may be the one serving them."""
    mask = _k32.GetLogicalDrives() if WINDOWS else 0
    return {chr(65 + i) for i in range(26) if mask >> i & 1}


async def _is_mounted(target: str) -> bool:
    """On a thread: looking at a mounted folder asks us, on the very loop this runs on."""
    return target[0] in used_letters() if WINDOWS else await asyncio.to_thread(os.path.ismount, target)


def _clear(target: str) -> None:
    """Make sure the folder is there and empty. After a crash the dead mount is still attached to it."""
    try:
        os.statvfs(target)  # os.stat may still be answered from the system's memory
    except FileNotFoundError:
        pass
    except OSError as e:
        if e.errno not in (errno.ENOTCONN, errno.EIO, errno.ENXIO):
            raise
        detach(target)
    if os.path.ismount(target):
        raise OSError(f"Something is already mounted at {target}. Unmount it, or choose another folder in Settings.")
    Path(target).mkdir(parents=True, exist_ok=True)
    if any(n != ".DS_Store" for n in os.listdir(target)):
        raise OSError(f"{target} has files in it, and the drive would hide them. Move them, or choose another folder in Settings.")


class Drive:
    def __init__(self, engine):
        self.e = engine
        self.port = 0
        self.token = secrets.token_urlsafe(32)
        self.mounted: str | None = None
        self.busy = ""
        self._direct: Mount | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._job = None
        self._rc: tuple[str, dict] | None = None
        self._tail: deque[str] = deque(maxlen=5)
        self._queue: list[dict] = []
        self._watchers: list[asyncio.Task] = []
        self._lock = asyncio.Lock()
        self.extra: dict[str, Mount] = {}   # drives that show one folder
        self._extra_lock = asyncio.Lock()
        self._wanted = False                # it should be there, but the driver is missing

    @property
    def direct(self) -> bool:
        return self.e.config["write_mode"] == "direct"

    @property
    def folder(self) -> str:
        """Where the drive appears outside Windows."""
        return self.e.config["mount_dir"] or str(Path.home() / self.e.config["label"].replace("/", " "))

    def view(self) -> dict:
        used = used_letters()
        return {"mounted": self.mounted, "busy": self.busy, "windows": WINDOWS, "fuse_help": tools.fuse_help(),
                "folder": None if WINDOWS else self.folder,
                "rclone": self.direct or bool(tools.rclone_path(self.e.config.root)), "winfsp": tools.winfsp_installed(),
                "extra": [{"id": d["id"], "label": d["label"], "letter": d["letter"], "mounted": self.extra[d["id"]].target if d["id"] in self.extra else "",
                           "path": self.e.manifest.path_of(n) if (n := self.e.manifest.by_id(d["folder"])) and not n.dead else ""} for d in self.e.config["drives"]],
                "letters": [x for x in "DEFGHIJKLMNOPQRSTUVWXYZ" if x not in used or self.mounted == f"{x}:"]}

    def ready(self) -> bool:
        return bool(tools.winfsp_installed() and (self.direct or self.port and tools.rclone_path(self.e.config.root)))

    async def set_up(self) -> None:
        """After signing in the drive appears by itself. Windows asks once whether the driver may be installed."""
        if self.ready():
            return await self.mount()
        self._wanted = True
        if WINDOWS and not tools.winfsp_installed() and not self.e.config["driver_asked"]:
            self.e.config.update(driver_asked=True)
            await self.get_driver()

    async def get_driver(self) -> None:
        if self.busy:
            return
        self.busy = "Installing WinFsp"
        self.e.emit()
        try:
            await tools.install_winfsp()
            self.e.log("WinFsp is installed.")
        finally:
            self.busy = ""
            self.e.emit()
        await self.tend()

    async def tend(self) -> None:
        """Mount as soon as the driver is there, however it got there."""
        if self._wanted and not self.busy and self.e.config["auto_mount"] and self.ready():
            self._wanted = False
            await self.mount()

    def queue_view(self) -> list[dict]:
        active = {t.path for t in self.e.transfers.values()}
        return [{"id": "queued", "path": "/" + q["name"], "kind": "up", "total": q["size"], "done": 0,
                 "state": "queued", "error": "", "started": 0} for q in self._queue if "/" + q["name"] not in active]

    # ------------------------------------------------------------ mounting

    def command(self, rclone: Path, target: str, rc_port: int) -> tuple[list[str], dict]:
        c, cache = self.e.config, self.e.config.cache_root / "drive"
        tmp = cache / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        conf = cache / "rclone.conf"
        conf.touch()
        # rclone cannot do without its disk cache here: Explorer opens copies for reading and writing and sends blocks
        # out of order, and with the cache off large copies then stop halfway.
        mode = ["--vfs-cache-mode=full", f"--vfs-cache-max-size={c['write_cache_gb']}G", "--vfs-cache-max-age=168h"]
        args = [str(rclone), "mount", "vaultmesh:", target, f"--config={conf}", f"--cache-dir={cache}", f"--temp-dir={tmp}",
                *mode, "--vfs-write-back=3s", "--vfs-read-chunk-size=16M", "--vfs-read-chunk-size-limit=256M",
                "--buffer-size=1M", "--dir-cache-time=5s", "--poll-interval=0", "--timeout=2h", "--contimeout=30s",
                "--low-level-retries=10", "--transfers=2", "--no-checksum", "--log-level=NOTICE",
                "--rc", f"--rc-addr=127.0.0.1:{rc_port}"]
        args += ["--read-only"] if c["read_only"] else []
        args += [f"--volname={c['label']}"] if WINDOWS or sys.platform == "darwin" else []
        args += ["-o", "FileSystemName=VaultMesh"] if WINDOWS else []
        # A named remote keeps the cache folder stable, so interrupted uploads resume after a restart.
        # Secrets go through the environment: command lines are visible to other processes.
        env = {**os.environ, "TMP": str(tmp), "TEMP": str(tmp), "TMPDIR": str(tmp),
               "RCLONE_CONFIG_VAULTMESH_TYPE": "webdav", "RCLONE_CONFIG_VAULTMESH_VENDOR": "owncloud",
               "RCLONE_CONFIG_VAULTMESH_URL": f"http://127.0.0.1:{self.port}/dav",
               "RCLONE_CONFIG_VAULTMESH_BEARER_TOKEN": self.token,
               "RCLONE_RC_USER": "vaultmesh", "RCLONE_RC_PASS": secrets.token_urlsafe(24)}
        return args, env

    async def mount(self) -> None:
        async with self._lock:
            if self.mounted:
                return
            self.e._need_ready()
            if not (rclone := tools.rclone_path(self.e.config.root)) and not self.direct:
                raise OSError("rclone is missing. Get it from the Drive panel.")
            if not tools.winfsp_installed():
                raise OSError(tools.fuse_help() or "WinFsp is missing. Install it from the Drive panel.")
            if WINDOWS:
                free = self.view()["letters"]
                letter = self.e.config["letter"]
                if letter not in free:
                    if not free:
                        raise OSError("Every drive letter is taken.")
                    self.e.log(f"Drive {letter}: is taken, using {free[-1]}: this time.")
                    letter = free[-1]
                target = f"{letter}:"
            else:
                target = self.folder
                await asyncio.to_thread(_clear, target)
            self.busy = "Mounting"
            self.e.emit()
            try:
                await (self._go_direct(target) if self.direct else self._launch(rclone, target))
            finally:
                self.busy = ""
                self.e.emit()

    async def _go_direct(self, target: str) -> None:
        for left in (2, 1, 0):  # FUSE-T refuses for a moment while its helper for an earlier mount is still ending
            try:
                return await self._try_direct(target)
            except OSError:
                if sys.platform != "darwin" or not left:
                    raise
                await asyncio.sleep(1)
                await asyncio.to_thread(_clear, target)

    async def _try_direct(self, target: str) -> None:
        self._direct = m = Mount(self.e, target)
        deadline = time.monotonic() + 30
        while not await _is_mounted(target):
            if not m.alive or time.monotonic() > deadline:
                self._direct = None
                await m.stop()
                raise OSError(f"The drive could not be mounted. {m.error}")
            await asyncio.sleep(0.05)
        self.mounted = target
        self._watchers = [asyncio.create_task(self._watch_direct(m))]
        self.e.log(f"Drive mounted at {target}")

    async def _watch_direct(self, m: Mount) -> None:
        while m.alive:
            await asyncio.sleep(1)
        if self._direct is m:
            self.mounted = self._direct = None
            self.e.log(f"The drive was unmounted unexpectedly. {m.error}", error=True)

    def unsaved(self) -> int:
        """Files a program has written to the drive that Telegram does not have yet."""
        names = {d.path for m in [self._direct] if m for d in m.files.unsaved()} | {i.path for i in self.e.outbox.items}
        return len(names) + sum(not d.posted for m in self.extra.values() for d in m.files.unsaved())

    # ------------------------------------------------------------ further drives, each showing one folder

    def add(self, path: str, label: str, letter: str) -> str:
        n = self.e.manifest.need(path)
        if not n.is_dir or n.id == "root":
            raise ValueError("Choose a folder. The whole drive has its own letter already.")
        if any(d["folder"] == n.id for d in self.e.config["drives"]):
            raise ValueError("That folder is a drive already.")
        row = {"id": secrets.token_hex(4), "folder": n.id, "label": label.strip()[:32] or n.name[:32], "letter": letter[:1].upper()}
        self.e.config.update(drives=[*self.e.config["drives"], row])
        return row["id"]

    async def drop(self, drive_id: str) -> None:
        await self.hide(drive_id)
        self.e.config.update(drives=[d for d in self.e.config["drives"] if d["id"] != drive_id])
        self.e.emit()

    async def show(self, drive_id: str) -> None:
        d = next((d for d in self.e.config["drives"] if d["id"] == drive_id), None)
        if d is None:
            raise ValueError("That drive is not in the list any more.")
        async with self._extra_lock:
            if drive_id in self.extra:
                return
            self.e._need_ready()
            if not tools.winfsp_installed():
                raise OSError(tools.fuse_help() or "WinFsp is missing. Install it from the Drive panel.")
            n = self.e.manifest.by_id(d["folder"])
            if n is None or n.dead:
                raise ValueError(f"The folder of {d['label']} was deleted.")
            if WINDOWS:
                used = used_letters()
                free = [x for x in "DEFGHIJKLMNOPQRSTUVWXYZ" if x not in used and x != self.e.config["letter"]]
                if not free:
                    raise OSError("Every drive letter is taken.")
                target = f"{d['letter'] if d['letter'] in free else free[-1]}:"
            else:
                target = str(Path.home() / d["label"].replace("/", " "))
                await asyncio.to_thread(_clear, target)
            m = Mount(self.e, target, self.e.manifest.path_of(n), d["label"])
            deadline = time.monotonic() + 30
            while not await _is_mounted(target):
                if not m.alive or time.monotonic() > deadline:
                    await m.stop()
                    raise OSError(f"{d['label']} could not be mounted. {m.error}")
                await asyncio.sleep(0.05)
            self.extra[drive_id] = m
            self.e.spawn(self._follow(drive_id, d["folder"], m), "A drive stopped")
            self.e.log(f"{d['label']} mounted at {target}")
            self.e.emit()

    async def _follow(self, drive_id: str, folder: str, m: Mount) -> None:
        """Keep showing the folder when it gets another name, and end with it."""
        while self.extra.get(drive_id) is m:
            n = self.e.manifest.by_id(folder)
            if not m.alive or n is None or n.dead:
                self.extra.pop(drive_id, None)
                await m.stop()
                self.e.emit()
                return
            m.window.root = self.e.manifest.path_of(n)
            await asyncio.sleep(0.5)

    async def hide(self, drive_id: str, force: bool = False) -> None:
        async with self._extra_lock:
            if m := self.extra.get(drive_id):
                if not force and (waiting := len(m.files.unsaved())):
                    raise ValueError(f"{waiting} file(s) are still waiting to upload. Try again when they finish.")
                del self.extra[drive_id]
                await m.stop()
                self.e.emit()

    async def show_all(self) -> None:
        for d in self.e.config["drives"]:
            try:
                await self.show(d["id"])
            except (OSError, ValueError) as e:
                self.e.fail(f"Could not mount {d['label']}", e)

    async def _launch(self, rclone: Path, target: str) -> None:
        rc_port = _free_port()
        args, env = self.command(rclone, target, rc_port)
        self._tail.clear()
        self._proc = proc = await asyncio.create_subprocess_exec(
            *args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
        if WINDOWS:
            self._job = _tie_to_us(proc.pid)
        self._rc = (f"http://127.0.0.1:{rc_port}", {"Authorization": aiohttp.encode_basic_auth("vaultmesh", env["RCLONE_RC_PASS"])})
        self._watchers = [asyncio.create_task(self._read_log(proc))]
        deadline = time.monotonic() + MOUNT_TIMEOUT  # a cold start behind an antivirus scan can be slow
        try:
            while not await _is_mounted(target):
                if proc.returncode is not None:
                    await asyncio.sleep(0.2)
                    raise OSError("rclone could not mount the drive. " + (self._tail[-1] if self._tail else ""))
                if time.monotonic() > deadline:
                    raise OSError("The drive did not appear within two minutes.")
                await asyncio.sleep(0.3)
        except BaseException:
            await self._end()
            raise
        self.mounted = target
        self._watchers += [asyncio.create_task(self._watch(proc)), asyncio.create_task(self._poll_queue())]
        self.e.log(f"Drive mounted at {target}")

    async def _read_log(self, proc) -> None:
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").strip()
            if line and not any(q in line for q in QUIET):
                self._tail.append(line)
                self.e.log(f"rclone: {line}")

    async def _watch(self, proc) -> None:
        await proc.wait()
        if self._proc is proc:
            self.mounted, self._proc, self._rc, self._queue = None, None, None, []
            self.e.log("The drive was unmounted unexpectedly.", error=True)

    async def unmount(self, force: bool = False) -> None:
        async with self._lock:
            if not self.mounted:
                return
            if not force:
                self._queue = await self._pending()
                if waiting := len(self._queue) + self.unsaved():
                    raise ValueError(f"{waiting} file(s) are still waiting to upload. Try again when they finish.")
            await self._end()
            self.e.log("Drive unmounted.")

    async def _end(self) -> None:
        proc, self._proc, self.mounted = self._proc, None, None
        direct, self._direct = self._direct, None
        if direct:
            await direct.stop()
        if proc and proc.returncode is None:
            try:
                await self._ask("core/quit")
                await asyncio.wait_for(proc.wait(), 5)
            except (TimeoutError, OSError, aiohttp.ClientError):
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
        for w in self._watchers:
            w.cancel()
        self._watchers, self._rc, self._queue = [], None, []
        if self._job:
            _k32.CloseHandle(self._job)
            self._job = None

    # ------------------------------------------------------------ rclone's own upload queue

    async def _ask(self, command: str) -> dict:
        if not self._rc:
            return {}
        url, headers = self._rc
        async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=5)) as web:
            async with web.post(f"{url}/{command}", json={}) as r:
                return await r.json() if r.ok else {}

    async def _pending(self) -> list[dict]:
        try:
            return (await self._ask("vfs/queue")).get("queue") or []
        except (TimeoutError, OSError, aiohttp.ClientError):
            return []

    async def _poll_queue(self) -> None:
        while True:
            queue = await self._pending()
            if queue != self._queue:
                self._queue = queue
                self.e.emit()
            await asyncio.sleep(2)

    async def forget(self, path: str) -> None:
        """After a cancel: drop the copy rclone would otherwise keep retrying."""
        if self.mounted and not self._direct and any("/" + q["name"] == path for q in await self._pending()):
            await asyncio.to_thread(Path(self.mounted + path).unlink, missing_ok=True)

    def open_file(self, path: str) -> None:
        """With the program this computer uses for such files."""
        if not self.mounted:
            raise ValueError("Mount the drive first. Other programs open files through it.")
        full = self.mounted + path.replace("/", "\\") if WINDOWS else self.mounted + path
        if WINDOWS:
            os.startfile(full)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", full])

    def open_in_files(self) -> None:
        if not self.mounted:
            raise ValueError("The drive is not mounted.")
        if WINDOWS:
            subprocess.Popen(["explorer.exe", self.mounted + "\\"])
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", self.mounted])


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
