"""Marks on file icons in File Explorer. The extension in shell/overlay asks here, through a named pipe, what to draw on a file.

It asks for every icon it draws and waits 40 ms at most, so answers come from memory only. Everything is off unless it is installed, which
needs an administrator once, because Windows reads the list of such extensions for all users."""

import asyncio
import contextlib
import ctypes
import sys
import time
from pathlib import Path

WINDOWS = sys.platform == "win32"
KEY, PIPE = r"Software\VaultMesh\Icons", r"\\.\pipe\VaultMesh.Icons."
CLASS = r"SOFTWARE\Classes\CLSID\{6F1F0C51-3A0E-4C55-9B7E-2D418A5C1001}\InprocServer32"
CONFLICT, SENDING, KEPT, NOTHING = b"c", b"s", b"k", b"-"


def library() -> Path | None:
    """The built extension, next to the packaged app or in the sources after shell/overlay/build.cmd."""
    for p in (Path(getattr(sys, "_MEIPASS", "")) / "VaultMeshIcons.dll", Path(__file__).parents[1] / "shell/overlay/build/VaultMeshIcons.dll"):
        if WINDOWS and p.is_file():
            return p
    return None


def installed() -> bool:
    if not WINDOWS:
        return False
    import winreg
    try:
        return Path(winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, CLASS)).is_file()
    except OSError:
        return False


def install(on: bool) -> None:
    """Windows asks for permission; regsvr32 calls the extension's own set-up. Blocks until it is done."""
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND), ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR),
                    ("args", wintypes.LPCWSTR), ("folder", wintypes.LPCWSTR), ("show", ctypes.c_int), ("inst", wintypes.HINSTANCE), ("ids", ctypes.c_void_p),
                    ("cls", wintypes.LPCWSTR), ("key", wintypes.HKEY), ("hot", wintypes.DWORD), ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE)]
    import winreg
    file = library() if on else library() or Path(winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, CLASS))
    if file is None:
        raise ValueError("The extension is not part of this copy. Build it with shell/overlay/build.cmd first.")
    shell, kernel = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    buf = ctypes.create_unicode_buffer(260)
    kernel.GetSystemDirectoryW(buf, 260)
    i = Info(size=ctypes.sizeof(Info), mask=0x40, verb="runas", file=str(Path(buf.value) / "regsvr32.exe"), args=f'/s {"" if on else "/u "}"{file}"', show=0)
    if not shell.ShellExecuteExW(ctypes.byref(i)):
        raise PermissionError("Windows did not get your permission. Nothing was changed." if ctypes.get_last_error() == 1223 else "Windows could not start the set-up.")
    code = wintypes.DWORD()
    kernel.WaitForSingleObject.argtypes, kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.DWORD], [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.WaitForSingleObject(i.process, 60_000)
    kernel.GetExitCodeProcess(i.process, ctypes.byref(code))
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle(i.process)
    if code.value or installed() != on:
        raise OSError(f"The set-up of the icons failed (code {code.value}).")


def _tell(paths: list[str], folders: list[str]) -> None:
    """Ask Explorer to draw these again."""
    notify = ctypes.WinDLL("shell32").SHChangeNotify
    notify.argtypes = [ctypes.c_long, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p]
    for p in paths:
        notify(0x2000, 0x0005, p, None)  # one item
    for p in folders:
        notify(0x1000, 0x0005, p, None)  # everything in a folder


class _Answer(asyncio.Protocol):
    def __init__(self, icons):
        self.icons = icons

    def connection_made(self, transport):
        self.to = transport

    def data_received(self, data):
        try:
            sign = self.icons.sign(data.decode("utf-16-le"))
        except Exception:  # noqa: BLE001 - a missing mark is better than an error for every icon
            sign = NOTHING
        self.to.write(sign)


class Icons:
    def __init__(self, engine):
        self.e = engine
        self.there, self._looked = False, 0.0
        self._pipe, self._letters = None, 0
        self._shown: dict[str, bytes] = {}
        self._kept: dict[str, tuple[float, bool]] = {}
        self._ready = -1

    def view(self) -> dict:
        return {"can": self.there or library() is not None, "on": self.there}

    # ------------------------------------------------------------ answering

    def _inside(self, path: str) -> str | None:
        """S:\\Films\\a.mp4 as a path of the drive."""
        letter, rest = path[:2].upper(), path[2:].replace("\\", "/").rstrip("/")
        d = self.e.drive
        if d.mounted and letter == d.mounted.upper():
            return rest or "/"
        for m in d.extra.values():
            if letter == m.target.upper() and m.window:
                return m.window.root + rest
        return None

    def sign(self, path: str) -> bytes:
        inside = self._inside(path)
        if not inside or inside == "/" or self.e.locked:
            return NOTHING
        from .manifest import fold
        key = fold(inside)
        if mark := self._shown.get(key):
            return mark
        n = self.e.manifest.find(inside)
        return KEPT if n and self._is_kept(n) else NOTHING

    def _is_kept(self, node) -> bool:
        o, now = self.e.offline_files, time.monotonic()
        if not o.pins():
            return False
        at, yes = self._kept.get(node.id, (0.0, False))
        if now - at > 10:  # looks at everything below a folder, so not for every icon
            yes = o.state(node, self.e.manifest) == "here"
            if len(self._kept) > 5000:
                self._kept.clear()
            self._kept[node.id] = now, yes
        return yes

    def _now(self) -> dict[str, bytes]:
        """What is on its way or in conflict, and the folders that hold it."""
        from .manifest import fold
        e = self.e
        sending = {t.path for t in e.transfers.values() if t.kind == "up" and t.state == "active"}
        for m in [e.drive._direct, *e.drive.extra.values()]:
            sending |= {d.path for d in m.files.unsaved()} if m else set()
        homes = {p["id"]: p["to"].rstrip("/") for p in e.config["syncs"]}
        fights = {f"{homes[c['pair']]}/{x}" for c in e.syncs.conflicts if c["pair"] in homes for x in (c["path"], c["other"]) if x}
        out: dict[str, bytes] = {}
        for paths, mark in ((sending, SENDING), (fights, CONFLICT)):  # a conflict counts more
            for p in paths:
                while p and p != "/":
                    out[fold(p)] = mark
                    p = p.rpartition("/")[0]
        return out

    # ------------------------------------------------------------ keeping up

    async def tend(self) -> None:
        if not WINDOWS:
            return
        if time.monotonic() - self._looked > 60 or not self._looked:
            self._looked, self.there = time.monotonic(), await asyncio.to_thread(installed)
        drives = [t for t in [self.e.drive.mounted, *(m.target for m in self.e.drive.extra.values())] if t] if self.there else []
        letters = sum(1 << ord(t[0].upper()) - 65 for t in drives)
        if letters and not self._pipe:
            session = ctypes.c_ulong()
            ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(session))
            try:
                self._pipe, = await asyncio.get_running_loop().start_serving_pipe(lambda: _Answer(self), f"{PIPE}{session.value}")
            except OSError:  # another copy of this app has it
                return
        if letters != self._letters and self._pipe:
            self._letters = letters
            await asyncio.to_thread(_write_letters, letters)
        if not self._pipe:
            return
        was, self._shown = self._shown, self._now()
        changed = {p for p in was.keys() | self._shown.keys() if was.get(p) != self._shown.get(p)}
        folders = set()
        if (ready := len(self.e.offline_files._ready) + 1_000_003 * len(self.e.offline_files.pins())) != self._ready:
            self._ready = ready
            self._kept.clear()
            folders = {"/"} | {p.rpartition("/")[0] or "/" for i in self.e.offline_files.pins() if (n := self.e.manifest.by_id(i)) and (p := self.e.manifest.path_of(n))}
        if changed or folders:
            await asyncio.to_thread(_tell, [x for p in changed for x in self._outside(p)], [x for p in folders for x in self._outside(p)])

    def _outside(self, path: str) -> list[str]:
        d, out = self.e.drive, []
        if d.mounted:
            out.append(d.mounted + path.replace("/", "\\"))
        for m in d.extra.values():
            root = m.window.root.casefold() if m.window else None
            if root and (path.casefold() + "/").startswith(root + "/"):
                out.append(m.target + (path[len(root):] or "/").replace("/", "\\"))
        return out

    async def switch(self, on: bool) -> None:
        await asyncio.to_thread(install, on)
        self._looked = 0.0
        await self.tend()
        self.e.emit()

    async def stop(self) -> None:
        if self._pipe:
            self._pipe.close()
            self._pipe, self._letters = None, 0
            with contextlib.suppress(OSError):
                await asyncio.to_thread(_write_letters, 0)


def _write_letters(letters: int) -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, KEY) as k:
        winreg.SetValueEx(k, "Letters", 0, winreg.REG_DWORD, letters)
