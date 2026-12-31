"""New versions of the packaged app, signed by its owner.

A release is a zip and a small JSON file next to it: {"payload": "<text>", "signature": "<base64>"}. The Ed25519 signature covers the text,
which names the version, the size and the SHA-256 of the zip. Only the key in release_key.py counts, so it does not matter where a release
comes from. The app folder:

    VaultMesh.exe, _internal/   what runs
    versions/<version>/         complete copies, of the version before and of the next one
    versions/<version>.json     every file in it with its SHA-256
    portable, data/             the owner's; never touched

A program cannot replace itself while it runs. It starts the copy in versions/, which waits for it to end and then changes places. A journal
lets a change that was cut off be finished, or undone."""

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import __version__
from .release_key import KEY

SIGNED = b"VaultMesh release 1\n"
VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){1,3}")
OWNERS = {"portable", "versions"}  # and everything called data...: never part of a release
MOST = 4 << 30
JOURNAL = ".change.json"


class Refused(ValueError):
    """Not a release of this app, or not an intact one."""


def number(version: str) -> tuple[int, ...]:
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise Refused("The release has no proper version number.")
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (4 - len(parts))


def system() -> str:
    machine = platform.machine().lower()
    return f"{sys.platform}-{ {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(machine, machine)}"


def notice() -> str:
    return f"vaultmesh-{system()}.json"


def opened(raw: bytes, key: str = KEY) -> dict:
    """The contents of a release notice, if the owner signed it."""
    if not key:
        raise Refused("This build has no key for updates. See packaging/README.md.")
    try:
        box = json.loads(raw)
        text = box["payload"].encode()
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(box["signature"]), SIGNED + text)
    except (InvalidSignature, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused("The update is not signed by the owner of this app. It was not used.") from e
    r = json.loads(text)
    number(r["version"])
    if r["system"] != system():
        raise Refused("That release is for another system.")
    if not re.fullmatch(r"[\w.-]+\.zip", r["file"]) or not 0 < r["size"] < MOST or not re.fullmatch(r"[0-9a-f]{64}", r["sha256"]):
        raise Refused("The release notice is not valid.")
    return r


def valid_source(text: str) -> str:
    text = text.strip()
    if text and not (urlsplit(text).scheme == "https" and urlsplit(text).hostname) and not Path(text).is_absolute():
        raise ValueError("Give an https address or the full path of a folder.")
    return text


async def _pieces(source: str, name: str, most: int):
    """The contents of one file in a folder or below an https address."""
    if urlsplit(source).scheme == "https":
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=60)) as c:
            url = source.rstrip("/") + "/" + name
            for _ in range(6):
                async with c.get(url, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        url = urljoin(url, r.headers["Location"])
                        if urlsplit(url).scheme != "https":
                            raise Refused("The address for updates leads to an unprotected one.")
                        continue
                    if r.status != 200:
                        raise OSError(f"The address for updates answered {r.status}.")
                    async for b in r.content.iter_chunked(1 << 20):
                        yield b
                    return
            raise OSError("The address for updates leads in circles.")
    f = await asyncio.to_thread(open, Path(source) / name, "rb")
    try:
        while most > 0 and (b := await asyncio.to_thread(f.read, 1 << 20)):
            most -= len(b)
            yield b
    finally:
        f.close()


async def check(source: str, current: str = __version__, key: str = KEY) -> dict | None:
    """The release waiting there, or None if it is not newer than this version."""
    raw = b""
    async for b in _pieces(valid_source(source), notice(), 1 << 20):
        raw += b
        if len(raw) > 1 << 20:
            raise Refused("The release notice is not valid.")
    r = opened(raw, key)
    return r if number(r["version"]) > number(current) else None


async def fetch(source: str, release: dict, app: Path, tell=lambda done: None) -> None:
    """Download, verify and unpack into versions/. Nothing that runs is changed."""
    versions = app / "versions"
    versions.mkdir(exist_ok=True)
    if shutil.disk_usage(app).free < release["size"] * 8:
        raise OSError(f"The update needs about {release['size'] * 8 >> 20} MB of free space here.")
    parcel, digest, got = versions / ".parcel.zip", hashlib.sha256(), 0
    try:
        with open(parcel, "w+b") as f:
            async for b in _pieces(source, release["file"], release["size"] + 1):
                got += len(b)
                if got > release["size"]:
                    break
                digest.update(b)
                await asyncio.to_thread(f.write, b)
                tell(got)
            if got != release["size"] or digest.hexdigest() != release["sha256"]:
                raise Refused("The update arrived damaged or was altered. It was not used.")
            f.flush()
            await asyncio.to_thread(_unpack, f, versions, release["version"])  # the very file that was checked, not opened again
    finally:
        parcel.unlink(missing_ok=True)


def _unpack(f, versions: Path, version: str) -> None:
    new = versions / ".new"
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir()
    total = 0
    with zipfile.ZipFile(f) as z:
        for i in z.infolist():
            p = PurePosixPath(i.filename)
            top = p.parts[0].lower() if p.parts else ""
            if not p.parts or p.is_absolute() or ".." in p.parts or "\\" in i.filename or ":" in i.filename or top in OWNERS or top.startswith(("data", ".")):
                raise Refused("The update holds a file in a place where it must not be.")
            total += i.file_size
            if total > MOST:
                raise Refused("The update is too large.")
            target = new.joinpath(*p.parts)
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as a, open(target, "xb") as b:
                shutil.copyfileobj(a, b, 1 << 20)
            if sys.platform != "win32" and i.external_attr >> 16 & 0o100:
                target.chmod(0o755)
    if not (new / exe_name()).is_file():
        raise Refused("The update does not hold the program.")
    _forget(versions, version)
    listed = _listing(new)
    new.rename(versions / version)
    _write(versions / f"{version}.json", listed)  # written last: without it the copy does not count


def exe_name() -> str:
    return "VaultMesh.exe" if sys.platform == "win32" else "VaultMesh"


def _write(file: Path, data) -> None:
    new = file.with_name(file.name + ".tmp")
    with open(new, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    new.replace(file)


def _listing(folder: Path) -> dict[str, str]:
    out = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            with open(p, "rb") as f:
                out[p.relative_to(folder).as_posix()] = hashlib.file_digest(f, "sha256").hexdigest()
    return out


def _forget(versions: Path, version: str) -> None:
    (versions / f"{version}.json").unlink(missing_ok=True)
    shutil.rmtree(versions / version, ignore_errors=True)
    if (versions / version).exists():
        raise OSError(f"The folder {versions / version} is in use.")


def kept(app: Path) -> list[str]:
    """Versions that lie here complete, newest first."""
    out = [f.stem for f in (app / "versions").glob("*.json") if VERSION.fullmatch(f.stem) and (f.parent / f.stem).is_dir()]
    return sorted(out, key=number, reverse=True)


def tidy(app: Path, current: str = __version__) -> None:
    """Keep the newest copy above this version and the newest below it."""
    if (app / "versions" / JOURNAL).exists():
        return
    have = kept(app)
    above, below = [v for v in have if number(v) > number(current)], [v for v in have if number(v) < number(current)]
    for v in set(have) - {*above[:1], *below[:1], current}:
        with contextlib.suppress(OSError):
            _forget(app / "versions", v)
    for name in (".new", ".incoming", ".outgoing"):
        shutil.rmtree(app / "versions" / name, ignore_errors=True)


# ---------------------------------------------------------------- changing places


def _move(a: Path, b: Path, until: float) -> None:
    """Virus scanners and a program that is just ending hold files for a moment."""
    while True:
        try:
            return a.rename(b)
        except FileNotFoundError:
            raise
        except OSError:
            if time.monotonic() > until:
                raise
            time.sleep(0.25)


def change(app: Path, version: str, old: str, patience: float = 60) -> None:
    """Make `version` the one that runs. Safe to call again after it was cut off anywhere; if it fails, everything is back as it was."""
    versions = app / "versions"
    journal, incoming, outgoing = versions / JOURNAL, versions / ".incoming", versions / ".outgoing"
    number(version), number(old)
    if journal.exists():
        plan = json.loads(journal.read_text("utf-8"))
    else:
        listed = json.loads((versions / f"{version}.json").read_text("utf-8"))
        for d in (incoming, outgoing):
            shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(versions / version, incoming)
        if _listing(incoming) != listed:
            raise Refused(f"The copy of version {version} is damaged. Download it again.")
        outgoing.mkdir()
        names = sorted((p.name for p in incoming.iterdir()), key=lambda n: n == exe_name())  # the program itself last
        plan = {"version": version, "old": old, "names": names, "had": [n for n in names if (app / n).exists()]}
        _write(journal, plan)
    until = time.monotonic() + patience
    try:
        for n in plan["names"]:
            if (incoming / n).exists():  # else this one has already changed places
                if n in plan["had"] and not (outgoing / n).exists():
                    _move(app / n, outgoing / n, until)
                _move(incoming / n, app / n, until)
    except OSError:
        until = time.monotonic() + patience
        for n in reversed(plan["names"]):
            if (outgoing / n).exists() or n not in plan["had"]:
                if (app / n).exists() and not (incoming / n).exists():
                    _move(app / n, incoming / n, until)
                if (outgoing / n).exists():
                    _move(outgoing / n, app / n, until)
        journal.unlink()
        raise
    if plan["old"] not in kept(app) and plan["old"] != plan["version"]:  # what ran until now stays, for going back
        shutil.rmtree(versions / plan["old"], ignore_errors=True)
        with contextlib.suppress(OSError):
            outgoing.rename(versions / plan["old"])
            _write(versions / f"{plan['old']}.json", _listing(versions / plan["old"]))
    journal.unlink()
    for d in (incoming, outgoing):
        shutil.rmtree(d, ignore_errors=True)


def helper(argv: list[str]) -> int:
    """`VaultMesh --change <app> <version> <old> <0|1> [arguments]`, run from versions/. Waits until its parent has ended."""
    app, version, old, again, *rest = argv
    with contextlib.suppress(OSError, AttributeError):
        sys.stdin.buffer.read()  # ends when the program that started this one does
    app = Path(app)
    code = 0
    try:
        change(app, version, old)
    except Exception as e:  # noqa: BLE001 - there is no window here; the app shows it when it runs again
        with contextlib.suppress(OSError):
            (app / "versions" / "problem.txt").write_text(str(e), "utf-8")
        code = 1
    if again == "1":
        subprocess.Popen([str(app / exe_name()), *rest], cwd=app, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=_clean(), creationflags=_FLAGS)
    return code


_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _clean() -> dict:
    """PyInstaller's own variables would make the next program believe it is a part of this one."""
    return {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI")) and k != "VAULTMESH_HOME"} | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}


def begin(app: Path, version: str, again: bool, args: list[str]) -> subprocess.Popen:
    """Hand over to the copy in versions/. It acts once this program has ended, because then its input closes."""
    if version not in kept(app):
        raise Refused(f"Version {version} is not here.")
    return subprocess.Popen([str(app / "versions" / version / exe_name()), "--change", str(app), version, __version__, str(int(again)), *args], cwd=app,
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean(), creationflags=_FLAGS)


def here() -> Path | None:
    """The folder of the packaged app; nothing when it runs from its sources, which Git updates."""
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None


class Updates:
    def __init__(self, engine):
        self.e, self.app = engine, here()
        self.found: dict | None = None
        self.done, self.error, self.busy = 0, "", False
        self.next: tuple[str, bool] | None = None  # version, start again
        self._kept: list[str] = []
        if self.app:
            tidy(self.app)
            self._kept = kept(self.app)
            problem = self.app / "versions" / "problem.txt"
            if problem.exists():
                self.error = f"The last change of version failed: {problem.read_text('utf-8')[:300]} Everything was left as it was."
                problem.unlink()

    def view(self) -> dict | None:
        if not self.app:
            return None
        now = number(__version__)
        return {"version": __version__, "key": bool(KEY), "found": self.found and {k: self.found.get(k) for k in ("version", "notes", "size")},
                "done": self.done, "busy": self.busy, "error": self.error, "next": self.next and self.next[0],
                "ready": next((v for v in self._kept if number(v) > now), ""), "back": next((v for v in self._kept if number(v) < now), "")}

    async def look(self, get: bool = False) -> bool:
        """Ask the source for a newer version, and download it if wanted. Returns whether there is one."""
        source = self.e.config["update_from"]
        if not self.app or not source or self.busy:
            return False
        self.busy, self.error, self.done = True, "", 0
        self.e.emit()
        try:
            self.found = await check(source)
            if self.found and get and self.found["version"] not in self._kept:
                def tell(n):
                    if n - self.done > 4 << 20:
                        self.done = n
                        self.e.emit()
                await fetch(source, self.found, self.app, tell)
                self._kept = await asyncio.to_thread(kept, self.app)
                self.e.log(f"Version {self.found['version']} is here and is installed when you choose.")
        except (OSError, aiohttp.ClientError, TimeoutError, ValueError, zipfile.BadZipFile) as e:
            self.error = str(e) if isinstance(e, ValueError) else f"The update could not be fetched: {e or type(e).__name__}"
        finally:
            self.busy = False
            self.e.emit()
        return bool(self.found) and not self.error

    async def tend(self) -> None:
        if self.e.config["update_auto"]:
            await self.look(get=True)

    def choose(self, version: str) -> None:
        if version not in self._kept:
            raise ValueError("That version is not here.")
        self.next = version, True

    def leave(self, asked: bool, args: list[str]) -> None:
        """Called last, when the program ends. `asked`: the owner quit it, so this is no shutdown of the computer."""
        version, again = self.next or ((v := self.view()) and v["ready"], False)
        if self.app and asked and version and (self.next or self.e.config["update_auto"]):
            self.helper = begin(self.app, version, again, args if again else [])
