"""One-way backups: folders of this computer are copied to the drive again and again, new and changed files only.

Nothing is ever deleted on the drive because it is gone here, and a changed file keeps its earlier versions. The drive
itself remembers what was copied: a file with the same size and date is up to date.
"""

import asyncio
import fnmatch
import hashlib
import os
import platform
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from . import places, retention
from .manifest import safe_name

IGNORED = ["node_modules/", ".venv/", "venv/", "__pycache__/", ".tox/", ".gradle/", ".cache/", "$RECYCLE.BIN/",
           "System Volume Information/", "Thumbs.db", "desktop.ini", ".DS_Store", "~$*", "*.tmp", "*.partial", "*.crdownload"]
RULES = ".driveignore"
AT_ONCE = 3
LEAST_PAUSE = 30             # seconds between two looks at a folder that changes all the time
SETTLE = 5                   # seconds a file must have been left alone
ONLINE_ONLY = 0x1000 | 0x40000 | 0x400000  # OneDrive placeholders: reading one would download it


class Rules:
    """The useful part of .gitignore: names, paths with a slash, a trailing slash for folders, ! to keep, # comments."""

    def __init__(self, lines: list[str], base: str = "", outer: "Rules | None" = None):
        self.outer, self.base = outer, base
        self.lines = [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]

    def skip(self, path: str, is_dir: bool) -> bool:
        """`path` is relative to the top of the backup, with forward slashes."""
        out = self.outer.skip(path, is_dir) if self.outer else False
        rel = path[len(self.base):].lstrip("/").lower()
        for line in self.lines:
            keep, pattern = line.startswith("!"), line.lstrip("!").lower()
            if pattern.endswith("/"):
                if not is_dir:
                    continue
                pattern = pattern[:-1]
            whole = "/" in pattern
            if fnmatch.fnmatchcase(rel if whole else rel.rsplit("/", 1)[-1], pattern.lstrip("/")):
                out = not keep
        return out


def scan(top: Path, avoid: list[Path]) -> tuple[list[tuple[str, str, int, float]], int]:
    """Every file worth copying as (relative path, full path, size, date), and how many could not be looked at."""
    found, unread = [], 0
    blocked = {os.path.normcase(str(p)) for p in avoid}

    def walk(folder: str, rel: str, rules: Rules) -> None:
        nonlocal unread
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError:
            unread += 1
            return
        if any(e.name == RULES for e in entries):
            try:
                rules = Rules(Path(folder, RULES).read_text("utf-8", "replace").splitlines(), rel, rules)
            except OSError:
                pass
        for e in entries:
            path = f"{rel}/{e.name}" if rel else e.name
            try:
                if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                    continue
                is_dir = e.is_dir()
                if rules.skip(path, is_dir) or os.path.normcase(e.path) in blocked:
                    continue
                if is_dir:
                    walk(e.path, path, rules)
                    continue
                st = e.stat()
                if not e.is_file() or getattr(st, "st_file_attributes", 0) & ONLINE_ONLY:
                    continue
                found.append((path, e.path, st.st_size, st.st_mtime))
            except OSError:
                unread += 1
    walk(str(top), "", Rules(IGNORED))
    return found, unread


def usual_folders() -> list[dict]:
    """Desktop, Documents and Pictures, wherever this system put them."""
    names = {"Desktop": "Desktop", "Documents": "Personal", "Pictures": "My Pictures"}
    out = []
    for name, key in names.items():
        path = Path.home() / name
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                    path = Path(os.path.expandvars(winreg.QueryValueEx(k, key)[0]))
            except OSError:
                pass
        if path.is_dir():
            out.append({"name": name, "path": str(path)})
    return out


def suggested() -> list[dict]:
    """Folders worth a button: the usual ones, saved games, and sticks that are plugged in."""
    out = usual_folders()
    out += [{"name": f"Game saves: {'/'.join(p.parts[-2:])}", "path": str(p)} for p in places.saves()]
    return out + [{"name": f"USB disk {v['path'].rstrip(os.sep)}", "path": v["path"]} for v in places.removable()]


def _git(repo: Path, *args: str) -> str:
    """Only ever reads the repository. Its own settings must not start programs, hence fsmonitor."""
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def _refs(repo: Path) -> str:
    """What the branches and tags point at, or nothing for a repository without commits."""
    refs = _git(repo, "for-each-ref", "--format=%(objectname) %(refname)")
    return hashlib.sha256(refs.encode()).hexdigest() if refs.strip() else ""


class Backups:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest
        self.running: dict | None = None
        self._next = self._ran = 0.0
        self._watching: tuple = ()
        self._plugged: set[str] = set()
        self._looked = 0.0
        self._watcher: asyncio.Task | None = None

    def rows(self) -> list[dict]:
        last = self.m.local("backups", {})
        return [b | last.get(b["id"], {}) for b in self.e.config["backups"]]

    async def add_found(self, folder: str, git: bool = False) -> dict:
        """Add a folder. One on a stick is remembered by the stick, whatever letter it gets next time."""
        for v in await asyncio.to_thread(places.removable):
            root = os.path.normcase(v["path"])
            if os.path.normcase(folder).startswith(root):
                return self.add(folder, git, v["id"], folder[len(v["path"]):].strip("\\/"))
        return self.add(folder, git)

    def add(self, folder: str, git: bool = False, volume: str = "", inside: str = "") -> dict:
        top = Path(folder).expanduser()
        if not top.is_absolute() or not top.is_dir():
            raise ValueError("That folder does not exist.")
        drive = self.e.drive.mounted
        if drive and os.path.normcase(str(top)).startswith(os.path.normcase(drive)):
            raise ValueError("That folder is on this drive already.")
        have = self.e.config["backups"]
        if git and not (top / ".git").exists():
            raise ValueError("That folder is not a Git repository.")
        if any(os.path.normcase(b["from"]) == os.path.normcase(str(top)) and bool(b.get("git")) == git and b.get("volume", "") == volume for b in have):
            raise ValueError("That folder is backed up already.")
        name = "Git " + top.name if git else top.name or f"USB {volume}"
        base = f"/Backup/{safe_name(platform.node(), 'This computer')}/{safe_name(name, 'Files')}"
        to, i = base, 2
        while any(b["to"].casefold() == to.casefold() for b in have):
            to, i = f"{base} {i}", i + 1
        new = {"id": uuid.uuid4().hex[:8], "from": str(top), "to": to} | ({"git": True} if git else {}) | ({"volume": volume, "inside": inside} if volume else {})
        self.e.config.update(backups=[*have, new])
        self.m.share(f"keep:{new['id']}", retention.clean(to, 30, 365, 0, True))  # a history worth the name of backup
        self._next = 0
        self.e.emit()
        return new

    def drop(self, backup_id: str) -> None:
        self.e.config.update(backups=[b for b in self.e.config["backups"] if b["id"] != backup_id])
        self.e.emit()

    def due(self) -> bool:
        return bool(self.e.config["backups"]) and not self.running and time.monotonic() >= self._next

    def watch(self) -> None:
        """Keep listening to the folders, so a change is copied soon instead of at the next look."""
        tops = tuple(b["from"] for b in self.e.config["backups"] if not b.get("volume") and os.path.isdir(b["from"]))
        if tops == self._watching and (not tops or self._watcher and not self._watcher.done()):
            return
        if self._watcher:
            self._watcher.cancel()
        self._watching = tops
        self._watcher = self.e.spawn(self._listen(tops), "Could not watch the backed up folders") if tops else None

    async def _listen(self, tops: tuple[str, ...]) -> None:
        import watchfiles

        rules = Rules(IGNORED)

        def matters(_, path: str) -> bool:
            top = next((t for t in tops if os.path.normcase(path).startswith(os.path.normcase(t))), "")
            segs = path[len(top):].replace("\\", "/").strip("/").split("/")
            return not any(rules.skip("/".join(segs[:i + 1]), i < len(segs) - 1) for i in range(len(segs)))
        async for _ in watchfiles.awatch(*tops, watch_filter=matters, debounce=2000, step=500, recursive=True,
                                         ignore_permission_denied=True):
            self._next = min(self._next, max(time.monotonic() + SETTLE + 1, self._ran + LEAST_PAUSE))

    async def run(self) -> None:
        if self.running or not self.e.config["backups"]:
            return
        self._ran = time.monotonic()
        self._next = time.monotonic() + self.e.config["backup_minutes"] * 60
        self.running = {"name": "", "done": 0, "total": 0}
        try:
            for b in list(self.e.config["backups"]):
                result = await self._one(b)
                self.m.set_local("backups", self.m.local("backups", {}) | {b["id"]: result})
        finally:
            self.running = None
            self.e.emit()

    async def notice_sticks(self) -> None:
        """A backed up stick was plugged in: copy it soon. The question is cheap, but still only asked every few seconds."""
        mine = {b["volume"] for b in self.e.config["backups"] if b.get("volume")}
        if not mine or time.monotonic() - self._looked < 5:
            return
        self._looked = time.monotonic()
        now = {v["id"] for v in await asyncio.to_thread(places.removable)} & mine
        if now - self._plugged:
            self._next = min(self._next, time.monotonic() + 3)
        self._plugged = now

    async def _git(self, b: dict, repo: Path) -> dict:
        """The whole history as one file that `git clone` opens. Sent only when a branch or tag moved."""
        try:
            refs = await asyncio.to_thread(_refs, repo)
            if not refs:
                return {"at": time.time(), "files": 0, "problem": "This repository has no commits yet."}
            path = f"{b['to']}/{safe_name(repo.name, 'repository')}.bundle"
            if self.m.local(f"git:{b['id']}") != refs or not self.m.find(path):
                self.e._check_writable()
                with tempfile.TemporaryDirectory(dir=self.e.config.root) as tmp:
                    file = Path(tmp, "all.bundle")
                    await asyncio.to_thread(_git, repo, "bundle", "create", "--quiet", str(file), "--all")
                    await self.e.receive(path, _content(str(file)), file.stat().st_size, level=-1, background=True)
                self.m.set_local(f"git:{b['id']}", refs)
                self.e.log(f"Backup of the repository {repo.name}: stored.")
            return {"at": time.time(), "files": 1, "problem": ""}
        except FileNotFoundError:
            return {"at": time.time(), "problem": "Git is not installed, or the repository is gone."}
        except subprocess.CalledProcessError as e:
            return {"at": time.time(), "problem": f"Git could not read it: {(e.stderr or '')[-160:].strip()}"}

    async def _one(self, b: dict) -> dict:
        top = Path(b["from"])
        if b.get("volume"):
            path = next((v["path"] for v in await asyncio.to_thread(places.removable) if v["id"] == b["volume"]), None)
            if path is None:
                return {"at": time.time(), "waiting": True}
            top = Path(path, b["inside"])
        if b.get("git"):
            return await self._git(b, top)
        if not await asyncio.to_thread(top.is_dir):
            return {"at": time.time(), "problem": "The folder is not there right now."}
        found, unread = await asyncio.to_thread(scan, top, [self.e.config.root, self.e.config.cache_root])
        there = {}
        if home := self.m.find(b["to"]):
            names = {home.id: ""}
            for n in self.m.subtree(home)[1:]:
                names[n.id] = f"{names[n.parent]}/{n.name}"
                if not n.is_dir:
                    there[names[n.id].casefold()] = n
        now, todo = time.time(), []
        for rel, full, size, mtime in found:
            n = there.get("/" + rel.casefold())
            if (n is None or n.size != size or abs(n.mtime - mtime) > 2) and not 0 <= now - mtime < SETTLE:
                todo.append((rel, full, size, mtime))
        self.running = {"name": top.name, "done": 0, "total": len(todo)}
        self.e.emit()
        failed, stop, turn = 0, None, asyncio.Semaphore(AT_ONCE)

        async def one(rel, full, size, mtime):
            nonlocal failed, stop
            async with turn:
                if stop:
                    return
                try:
                    self.e._check_writable()
                    if self.e.offline:
                        raise OSError("No internet connection.")
                except Exception as e:  # noqa: BLE001 - on hold, locked, read-only or offline: nothing else will work either
                    stop = str(e)
                    return
                try:
                    await self.e.receive(f"{b['to']}/{rel}", _content(full), size, mtime, level=-1, background=True)
                except Exception:  # noqa: BLE001 - open elsewhere, changed meanwhile, cancelled: next time
                    failed += 1
                if self.running:
                    self.running["done"] += 1
        async with self.e.together([(f"{b['to']}/{rel}", full, size, mtime) for rel, full, size, mtime in todo]):
            await asyncio.gather(*(one(*t) for t in todo))
        copied = self.running["done"] - failed if self.running else 0
        problem = stop or (f"{failed + unread} file(s) could not be copied. They are tried again next time." if failed + unread else "")
        if copied or problem:
            self.e.log(f"Backup of {top.name}: {copied} file(s) copied. {problem}".strip(), error=bool(problem))
        return {"at": time.time(), "files": len(found), "problem": problem}


async def _content(path: str):
    f = await asyncio.to_thread(open, path, "rb")
    try:
        while chunk := await asyncio.to_thread(f.read, 1 << 20):
            yield chunk
    finally:
        f.close()
