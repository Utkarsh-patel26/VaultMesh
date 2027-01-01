"""Ties it together: account, manifest exchange, transfers, background chores."""

import asyncio
import base64
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import zlib
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import (
    autostart,
    chunks,
    foresight,
    frames,
    media,
    power,
    providers,
    rebuild,
    retention,
    sealing,
    shellmenu,
    sorter,
    updates,
)
from .backup import Backups
from .cargo import NO_INTERNET, BlockCache, Cargo, Locked
from .carrier import MARK, SNAPSHOT, Gone, SignedOut
from .carrier.local import LocalCarrier
from .caster import Caster
from .config import Config
from .config import home as usual_home
from .database import Unreadable
from .drive import Drive
from .fleet import Fleet
from .guard import Frozen, Surge, looks_encrypted, sampled, secret_in, suspicious_rename
from .harbor import Harbor
from .history import History
from .icons import Icons
from .keys import Keys
from .lan import LOOK_EVERY, Lan
from .library import Library
from .manifest import Manifest, Node, NotFound, WrongKind, content, ref, safe_name, split
from .notices import Notices
from .offline import Offline
from .outbox import Outbox
from .reader import StoredFile
from .session import screen_locked
from .sync import EVERY as SYNC_EVERY
from .sync import Syncs

MAGIC = b"STOW1\n"
PULL_EVERY = 60
PUSH_DELAY = 15
TEND_EVERY = 120
CHECK_EVERY = 1800
SWEEP_EVERY = 600
SCRUB_EVERY = 900
LISTS_EVERY = 3600
OFFLINE_EVERY = 60
RETRY_OFFLINE = 15
WATCH_LOCK = 5
RESEAL_EVERY = 900
SORT_EVERY = 30
READ_EVERY = 60
POWER_EVERY = 240
FLIGHT_KEPT = 86400          # what arrived of an upload that broke off
GRACE = 900                  # how long other computers have to say that they use a message too


FORESEEN = 2 << 20  # bytes fetched of a file that is probably opened next

PACK_FROM, PACK_FILES, PACK_SIZE = 4, 500, 16 << 20  # small files that share a message


@dataclass
class Transfer:
    path: str
    kind: str                  # up | down
    total: int | None
    done: int = 0
    state: str = "active"      # active | failed
    error: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    started: float = field(default_factory=time.time)
    task: asyncio.Task | None = None
    paused: bool = False
    level: int = 0             # 1 before the others of its kind, -1 after them
    background: bool = False   # keeps to the hours for background transfers
    held: set = field(default_factory=set)  # messages this upload shares blocks with

    def view(self) -> dict:
        return {"id": self.id, "path": self.path, "kind": self.kind, "total": self.total, "done": self.done,
                "state": self.state, "error": self.error, "started": self.started,
                "paused": self.paused, "first": self.level > 0, "level": self.level}


class Cancelled(Exception):
    """The user cancelled this upload."""


class Engine:
    def __init__(self, root: Path, demo: bool = False):
        self.config = Config(root)
        self.demo = demo
        self.windowed = False  # started as the app with its window
        self.manifest = self._open_list()
        self.manifest.on_change = self._changed
        self.cache = BlockCache(self.config.cache_root / "blocks", self.config["read_cache_mb"] << 20, self._disk_key())
        self.carrier = None
        self.cargo: Cargo | None = None
        self._confirmed = ContextVar("confirmed_packs", default=frozenset())
        self.harbor = Harbor(self.manifest, self)
        self.drive = Drive(self)
        self.outbox = Outbox(self)
        self.offline_files = Offline(self, self.config.cache_root / "offline")
        self.history = History(self)
        self.library = Library(self)
        self.notices = Notices(self)
        self.caster = Caster(self)
        self.power: dict = {}
        self._foreseeing: asyncio.Task | None = None
        self.shelf = media.Shelf(self.config.cache_root / "shelf", self._disk_key())
        self.backups = Backups(self)
        self.syncs = Syncs(self)
        self.keys = Keys(self)
        self.updates = updates.Updates(self)
        self.icons = Icons(self)
        self.lan = Lan(self)
        self.paused = False          # every upload waits
        self.touched = time.monotonic()
        self._screen_seen = 0.0
        self.status = "signed-out"   # signed-out | connecting | qr | code | password | ready
        self.offline = False
        self._joining: asyncio.Future | None = None  # the files are shown already, the connection is still being made
        self.user: dict | None = None
        self.qr: dict | None = None
        self.locked = False
        self._old_keys: dict[str, bytes] = {}
        self.resealing: dict | None = None
        self.sync_error = ""
        self.importing: dict | None = None
        self.revision = 0            # grows whenever the file tree changes
        self.surge = Surge()
        self.transfers: dict[str, Transfer] = {}
        self.lines: deque[dict] = deque(maxlen=400)
        self.listeners: set = set()
        self.channel_lock = asyncio.Lock()
        self._exchange = asyncio.Lock()
        self._chores_lock = asyncio.Lock()
        self._refused: dict[str, float] = {}
        self._foreign_vault: dict | None = None
        self._jobs: set[asyncio.Task] = set()
        self._chores: asyncio.Task | None = None
        self._apart: dict[str, asyncio.Task] = {}
        self._login: asyncio.Task | None = None
        self._due: dict[str, float] = {}
        self._file_log = logging.getLogger(f"vaultmesh.{id(self)}")
        self._file_log.propagate = False
        self._file_log.setLevel(logging.INFO)
        handler = RotatingFileHandler(root / "vaultmesh.log", maxBytes=1 << 20, backupCount=2, encoding="utf-8", delay=True)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self._file_log.addHandler(handler)
        if self.config.problem:
            self.log(self.config.problem)

    def _disk_key(self) -> bytes:
        return bytes.fromhex(self.config["disk_key"])

    def _open_list(self) -> Manifest:
        """Encrypted, because names tell a lot. If it does not open, it is set aside and the list comes from Telegram."""
        path = self.config.root / "manifest.db"
        try:
            return Manifest(path, self.config["device"], key=self.config["disk_key"])
        except Unreadable as e:
            aside = path.with_name(time.strftime("manifest.unreadable-%Y%m%d-%H%M%S.db"))
            path.replace(aside)
            for extra in ("-wal", "-shm"):
                path.with_name(path.name + extra).unlink(missing_ok=True)
            self.config.problem = f"{e} It was set aside as {aside.name}, and the list is read from Telegram."
            return Manifest(path, self.config["device"], key=self.config["disk_key"])

    # ------------------------------------------------------------ telling the interface

    def log(self, text: str, error: bool = False) -> None:
        self.lines.append({"at": time.time(), "text": text, "error": error})
        self._file_log.info(text)
        self.emit()

    def emit(self) -> None:
        for wake in self.listeners:
            wake()

    def _changed(self) -> None:
        self.revision += 1
        self.manifest.set_local("dirty", True)
        self._due["push"] = time.monotonic() + PUSH_DELAY
        self.emit()

    def spawn(self, coro, what: str) -> asyncio.Task:
        """Background work whose failure is logged instead of lost."""
        async def run():
            try:
                await coro
            except SignedOut as e:
                await self._dropped(str(e))
            except Exception as e:  # noqa: BLE001
                self.fail(what, e)
        t = asyncio.create_task(run())
        self._jobs.add(t)
        t.add_done_callback(self._jobs.discard)
        return t

    def fail(self, what: str, e: BaseException) -> None:
        self.log(f"{what}: {e or type(e).__name__}", error=True)
        self._file_log.info("".join(traceback.format_exception(e)))

    def state(self) -> dict:
        c = self.config
        return {
            "providers": providers.names(self.config.root) if self.status == "signed-out" else [], "provider": (c["provider"] or {}).get("name"),
            "status": self.status, "offline": self.offline and not self._joining, "demo": self.demo, "user": self.user, "qr": self.qr,
            "revision": self.revision, "has_key": bool(c["api_id"] and c["api_hash"]), "stats": self.manifest.stats(),
            "drive": self.drive.view(),
            "transfers": [t.view() for t in self.transfers.values()] + self.drive.queue_view(),
            "vault": {"exists": self.has_vault, "locked": self.locked, "seal": c["seal_uploads"],
                      "left": self.manifest.local("reseal_left", 0), "resealing": self.resealing},
            "sync": {"pending": bool(self.manifest.local("dirty")), "at": self.manifest.local("synced_at"),
                     "error": self.sync_error},
            "paused": self.paused, "recovery": bool((self._vault() or {}).get("recovery")),
            "offline_files": {"busy": self.offline_files.busy, "bytes": self.offline_files.held, "count": len(self.offline_files.pins())},
            "backups": {"rows": self.backups.rows(), "running": self.backups.running},
            "syncs": self.syncs.view(), "lan": self.lan.view(), "keys": self.keys.view(),
            "searches": [{"id": i} | r for i, r in self.manifest.shared_prefix("find:").items()],
            "playlists": [{"id": i, "name": r["name"], "count": len(r["ids"])} for i, r in self.manifest.shared_prefix("play:").items()],
            "reading": self.library.left, "speeds": list(self.notices.speeds), "power": self.power, "waits": self.waits(), "cast": self.caster.now,
            "hooks": c["hooks"],
            "keep_rules": [{"id": i} | r for i, r in self.manifest.shared_prefix("keep:").items()],
            "sort_rules": [{"id": i} | r for i, r in self.manifest.shared_prefix("sort:").items()],
            "api_keys": [{k: v for k, v in key.items() if k != "hash"} for key in c["api_keys"]],
            "stores": self.fleet.brief() if self.fleet and self.status == "ready" else None,
            "updates": self.updates.view(), "icons": self.icons.view(), "alerts": self.manifest.local("alerts", []), "frozen": len(self.frozen),
            "health": {"at": self.manifest.local("scrubbed_at"), "checked": len(self.manifest.local("checked", {}))},
            "imports": {"running": self.importing, "at": self.manifest.local("imported_at"),
                        "count": len(self.harbor.sources())},
            "settings": {k: c[k] for k in ("folder_channels", "letter", "label", "auto_mount", "write_mode",
                                           "write_cache_gb", "read_cache_mb", "trash_days", "import_auto", "import_mode",
                                           "import_minutes", "import_time", "start_hidden", "theme", "privacy", "read_only", "up_limit_kb",
                                           "down_limit_kb", "scrub_mb_day", "lock_minutes", "lock_with_screen",
                                           "list_backups", "backup_minutes", "part_mb", "share_blocks", "hours_from", "hours_to", "restore_days", "api_port", "shortcuts",
                                           "read_files", "pause_metered", "pause_battery", "send_menu", "foresee", "lan", "lan_name", "phone", "language", "update_from", "update_auto")}
            | {"cache_dir": str(c.cache_root), "data_dir": str(c.root), "api_id": c["api_id"]},
            "cache_bytes": self.cache.bytes, "log": list(self.lines)[-150:],
        }

    # ------------------------------------------------------------ account

    async def start(self) -> None:
        """Resume the saved session if there is one."""
        if self.demo:
            self.carrier = LocalCarrier(self.config.root / "demo-telegram")
            self.user = {"id": 0, "name": "Demo", "username": "", "phone": ""}
            await self._aboard()
        elif self.config["provider"]:
            self._login = self.spawn(self._use_provider(self.config["provider"]), "Could not open the storage")
        elif self.config["session"] and self.config["api_id"]:
            self._login = self.spawn(self._resume(), "Could not sign in")

    async def _use_provider(self, choice: dict) -> None:
        self.status = "connecting"
        self.emit()
        try:
            self.carrier = await providers.make(self.config.root, choice["name"], choice.get("options", {}))
            self.user = {"id": 0, "name": choice.get("label") or choice["name"], "username": "", "phone": ""}
            await self._aboard()
        except Exception:
            self.status, self.user = "signed-out", None
            raise

    async def use_provider(self, name: str, options: dict) -> None:
        """Store files somewhere other than Telegram. Each data folder belongs to one place."""
        if self.demo or self.status not in ("signed-out", "qr", "code"):
            raise ValueError("Sign out before choosing another storage.")
        if self.config["account"] is not None or self.manifest.files():
            raise ValueError("This data folder belongs to a Telegram account. Start with --data and another folder.")
        await self.cancel_login()
        choice = {"name": name, "options": options, "label": options.get("path") or options.get("remote") or name}
        await self._use_provider(choice)
        self.config.update(provider=choice)

    def _client(self, session: str | None = None):
        from .carrier.telegram import TelegramCarrier
        if not (self.config["api_id"] and self.config["api_hash"]):
            raise ValueError("Add your Telegram app key first.")
        return TelegramCarrier(self.config["api_id"], self.config["api_hash"], session,
                               lambda s: self.log(f"Telegram asked to slow down. Continuing in {s} s."),
                               lambda key, data: self.cache.uploaded(key, data))

    async def _resume(self) -> None:
        self.status = "connecting"
        self.emit()
        if await self._resume_at_once():
            return
        delay = 3
        while True:
            carrier = self._client(self.config["session"])
            try:
                async with asyncio.timeout(40):
                    await carrier.connect()
                    self.user = await carrier.me()
                self.offline = False
                if self.user is None:
                    await carrier.close()
                    await self._dropped("Telegram ended this session. Sign in again.")
                    return
                self.carrier = carrier
                await self._aboard()
                return
            except (TimeoutError, OSError):  # no network yet: the session is still good
                if self.config["hold"] and (who := self.manifest.local("user")) and who["id"] == self.config["account"]:
                    self.offline, self.user, self.carrier = True, who, carrier  # it reconnects by itself
                    carrier.assume_hold(self.config["hold"])
                    await self._aboard()
                    return
                self.status = "connecting"
                await carrier.close()
                self.offline = True
                self.emit()
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
            except Exception:
                await carrier.close()
                self.carrier, self.status = None, "signed-out"
                raise

    async def _resume_at_once(self) -> bool:
        """Show the files and the drive from the list kept here, and connect meanwhile. Whatever needs Telegram waits for that."""
        who = self.manifest.local("user")
        if not self.config["hold"] or not who or who["id"] != self.config["account"]:
            return False
        carrier = await asyncio.to_thread(self._client, self.config["session"])  # loading Telethon takes a second
        if not hasattr(carrier, "opening"):
            return False
        loop = asyncio.get_running_loop()
        carrier.assume_hold(self.config["hold"])
        carrier.opening, self._joining = loop.create_future(), loop.create_future()
        carrier.opening.add_done_callback(lambda f: f.cancelled() or f.exception())
        self.offline, self.user, self.carrier = True, who, carrier
        try:
            await self._aboard()
            try:
                async with asyncio.timeout(40):
                    await carrier.connect()
                    me = await carrier.me()
            except (TimeoutError, OSError):
                self._open(carrier, ConnectionError(NO_INTERNET))
                self.log("No internet connection. Your files are listed, and those kept on this computer open.")
                self._due["pull"] = time.monotonic() + RETRY_OFFLINE  # it reconnects by itself
                return True
            if me is None:
                self._open(carrier, ConnectionError(NO_INTERNET))
                raise SignedOut("Telegram ended this session. Sign in again.")
            self.user = me
            self._open(carrier)
            try:
                async with self._chores_lock:
                    self.config.update(hold=await carrier.open_hold(self.config["hold"]))
                    self.manifest.set_local("user", me)
                    await self.pull()
                self.offline = False
                self.log(f"Signed in as {me['name']}.")
            except SignedOut:
                raise
            except (OSError, ValueError) as e:
                self.sync_error = str(e)
                self.fail("Could not read the saved file list", e)
                self._due["pull"] = time.monotonic() + RETRY_OFFLINE
            return True
        finally:
            self._open(carrier, ConnectionError(NO_INTERNET))
            joined, self._joining = self._joining, None
            if joined and not joined.done():
                joined.set_result(None)
            self.emit()

    @staticmethod
    def _open(carrier, error: BaseException | None = None) -> None:
        gate, carrier.opening = carrier.opening, None
        if gate and not gate.done():
            gate.set_exception(error) if error else gate.set_result(None)

    async def _joined(self) -> None:
        if self._joining:
            await asyncio.shield(self._joining)

    async def _dropped(self, why: str) -> None:
        self.log(why, error=True)
        self.config.update(session=None)
        await self._stop_work(force=True)
        self.status, self.user = "signed-out", None
        self.emit()

    async def set_app_key(self, api_id: str, api_hash: str) -> None:
        api_id, api_hash = str(api_id).strip(), str(api_hash).strip().lower()
        if not api_id.isdigit() or not 4 <= len(api_id) <= 12:
            raise ValueError("The api_id is a number, usually 7 or 8 digits.")
        if len(api_hash) != 32 or set(api_hash) - set("0123456789abcdef"):
            raise ValueError("The api_hash is 32 characters, only 0-9 and a-f.")
        if self.status not in ("signed-out", "qr", "code"):
            raise ValueError("Sign out before changing the app key.")
        await self.cancel_login()
        self.config.update(api_id=int(api_id), api_hash=api_hash)
        self.emit()

    async def cancel_login(self) -> None:
        if self._login and not self._login.done():
            self._login.cancel()
            with suppress(asyncio.CancelledError):
                await self._login
        self._login = None
        if self.status != "ready":
            if self.carrier:
                await self.carrier.close()
                self.carrier = None
            self.status, self.qr, self.offline = "signed-out", None, False
        self.emit()

    async def begin_qr(self) -> None:
        if self.status == "ready":
            raise ValueError("Already signed in.")
        await self.cancel_login()
        self.carrier = self._client()

        def show(url: str, expires: float) -> None:
            self.qr, self.status = {"url": url, "expires": expires}, "qr"
            self.emit()

        async def run() -> None:
            try:
                await self.carrier.connect()
                if await self.carrier.qr(show):
                    self.status, self.qr = "password", None
                    self.emit()
                else:
                    await self._signed_in()
            except Exception:
                if self.status == "qr":
                    self.status, self.qr = "signed-out", None
                raise
        self._login = self.spawn(run(), "QR sign-in failed")

    async def begin_phone(self, phone: str) -> None:
        digits = "".join(ch for ch in phone if ch.isdigit())
        digits = digits.removeprefix("00")
        if len(digits) < 8:
            raise ValueError("Include the country code, for example +91 98765 43210.")
        await self.cancel_login()
        self.carrier = self._client()
        await self.carrier.connect()
        await self.carrier.send_code("+" + digits)
        self.status = "code"
        self.emit()

    async def enter_code(self, code: str) -> None:
        if self.status != "code":
            raise ValueError("Ask for a code first.")
        if await self.carrier.enter_code(code.strip()):
            self.status = "password"
            self.emit()
        else:
            await self._signed_in()

    async def enter_password(self, password: str) -> None:
        if self.status != "password":
            raise ValueError("No password is needed right now.")
        await self.carrier.enter_password(password)
        await self._signed_in()

    async def _signed_in(self) -> None:
        self.user, self.qr = await self.carrier.me(), None
        if self.config["account"] not in (None, self.user["id"]):
            self.library.clear()
            self.manifest.wipe()  # another account's files have no place here
            self.config.update(hold=None, master_key=None, seal_uploads=False)
        self.config.update(session=self.carrier.session, account=self.user["id"])
        try:
            await self._aboard()
        except (TimeoutError, OSError) as e:  # signed in, but the connection failed right after
            self.fail("Could not open your files yet", e)
            await self.carrier.close()
            self.carrier = None
            self._login = self.spawn(self._resume(), "Could not sign in")

    async def _aboard(self) -> None:
        """Signed in: open the main channel, catch up with other computers, start chores, mount."""
        self.status = "connecting"
        self.emit()
        if not self.demo and not self.config["provider"] and hasattr(self.carrier, "open_hold") and not self.offline:
            hold = await self.carrier.open_hold(self.config["hold"])
            self.config.update(hold=hold)
            self.manifest.set_local("user", self.user)
        self.spawn(self.keys.look(), "Could not ask Windows Hello")
        self._gather()
        self.cargo = Cargo(self.carrier, self.cache, self._master, self._key)
        self.cargo.part_size = self.config["part_mb"] << 20
        self._reindex()
        self.cargo.offline = self.offline_files
        self.cargo.neighbours = lambda part, i: self.lan.block(part, i) if self.lan.peers else _nothing()
        self.cargo.reachable = lambda chat, msg: self.fleet.readable(chat, msg) if self.fleet else not self.offline or self._joining is not None
        self._set_limits()
        self._check_lock()
        try:
            if not self.offline:
                await self.pull()
        except (OSError, ValueError) as e:
            self.sync_error = str(e)
            self.fail("Could not read the saved file list", e)
        if not self.locked and not self.sync_error:
            self.manifest.enlist()
        self.outbox.open()
        self.status = "ready"
        if not self._joining:
            self.log("No internet connection. Your files are listed, and those kept on this computer open." if self.offline
                     else f"Signed in as {self.user['name']}.")
        now = time.monotonic()
        self._due = {"pull": now + PULL_EVERY, "tend": now + 10, "check": now + 300, "sweep": now + 60, "push": now + 2,
                     "scrub": now + 600, "lists": now + 120, "keep": now + 20, "lock": now + WATCH_LOCK,
                     "reseal": now + 60, "sort": now + SORT_EVERY, "read": now + 20, "power": now + 3, "day": now + 60, "fleet": now + 8, "sync": now + 12, "lan": now + 6, "update": now + 90, "icons": now + 4, "resume": now + 5, "outbox": now + 3, "drive": now + 5}
        if self.offline:
            self._due["pull"] = now + RETRY_OFFLINE
        self.touched = time.monotonic()
        self._chores = asyncio.create_task(self._run_chores())
        if self.config["auto_mount"] and not self.demo:
            self.spawn(self.drive.set_up(), "Could not mount the drive")
        if self.windowed and not self.demo and not self.config["settled_in"] and self.config.root == usual_home() and "VAULTMESH_HOME" not in os.environ:
            self.spawn(self.settle_in(), "Could not set up starting by itself")
        if self.config["auto_mount"] and self.config["drives"] and not self.demo:
            self.spawn(self.drive.show_all(), "Could not mount every drive")

    async def settle_in(self) -> None:
        """Once, after the first sign-in: the drive is there after every restart, and there is an icon to open the window.
        Whoever switches it off or deletes the icons is not overruled later. Portable copies and other data folders leave no traces."""
        self.config.update(settled_in=True)
        autostart.turn(True)
        self.log("VaultMesh now starts by itself when you sign in to this computer, without a window. Settings, Drive turns that off.")
        if sys.platform == "win32":
            await asyncio.to_thread(autostart.add_shortcuts)
            self.log("To open the window, use the VaultMesh icon on the desktop, in the Start menu or next to the clock.")

    @property
    def fleet(self) -> Fleet | None:
        return self.carrier if isinstance(self.carrier, Fleet) else None

    def _gather(self, force: bool = False) -> None:
        """Look after several storages as soon as there is more than one, here or on another computer."""
        if not self.fleet and self.carrier and (force or self.config["stores"] or self.manifest.shared_prefix("store:")):
            self.carrier = Fleet(self, self.carrier)
            if self.cargo:
                self.cargo.carrier = self.carrier
            if self.config["stores"]:
                self.spawn(self.fleet.connect(), "Could not open the other storages")

    async def _tend_fleet(self) -> None:
        if self.fleet:
            await self.fleet.tend()

    def _reindex(self) -> None:
        """Learn which blocks are stored. Trash counts: its messages stay until they are swept."""
        if self.cargo:
            self.cargo.index = chunks.Index()
            for parts in self.manifest.stored_parts():
                self.cargo.index.add(parts)
            for f in self.manifest.local("flight", {}).values():
                self.cargo.index.add(f["parts"])

    async def sign_out(self) -> None:
        if waiting := self.outbox.waiting():
            raise ValueError(f"{waiting} file(s) are still waiting to upload. Try again when they finish.")
        if self.status == "ready" and self.manifest.local("dirty") and not self.locked:
            await self.exchange()  # raises if the file list cannot be saved, before anything is erased
        await self._stop_work(close=False)
        await self.offline_files.clear()
        self.config.update(backups=[], syncs=[])
        shutil.rmtree(self.history.folder, ignore_errors=True)
        if self.carrier and hasattr(self.carrier, "sign_out"):
            await self.carrier.sign_out()
        elif self.carrier:
            await self.carrier.close()
        self.carrier = None
        self.library.clear()
        self.manifest.wipe()
        self.cache.clear()
        self.config.update(session=None, account=None, hold=None, master_key=None, seal_uploads=False, provider=None, stores={}, hello=None, drives=[])
        self.status, self.user, self.locked, self._foreign_vault = "signed-out", None, False, None
        self.log("Signed out. Your files stay on Telegram.")

    async def _stop_work(self, close: bool = True, force: bool = False) -> None:
        if force:
            self.outbox.stop()
        await self.drive.unmount(force)  # may refuse, so it goes first
        for i in list(self.drive.extra):
            await self.drive.hide(i, force)
        if self._chores:
            self._chores.cancel()
            self._chores = None
        for t in list(self.transfers.values()):
            if t.task:
                t.task.cancel()
        if close and self.carrier:
            await self.carrier.close()
            self.carrier = None

    async def stop(self) -> None:
        """Quit: unmount, then save the file list if it changed."""
        if self.status == "stopped":
            return
        await self.icons.stop()
        self.outbox.stop()
        await self.drive.unmount(force=True)  # queued copies stay in the write cache and resume next time
        for i in list(self.drive.extra):
            await self.drive.hide(i, force=True)
        if self.status == "ready" and self.manifest.local("dirty") and not self.locked:
            try:
                async with asyncio.timeout(30):
                    await self.exchange()
            except Exception as e:  # noqa: BLE001 - it is saved locally and goes out next time
                self.fail("The file list will be saved to Telegram next time", e)
        await self.caster.stop()
        await self.lan.stop()
        await self.notices.keep_day()
        await self.cancel_login()
        await self._stop_work(force=True)
        for j in list(self._jobs):
            j.cancel()
        if self.cargo:
            self.cargo.close()
        if self._jobs:  # let them close their files, but never let one of them keep the app from quitting
            await asyncio.wait(self._jobs, timeout=5)
        self.status = "stopped"
        self.manifest.close()
        for h in list(self._file_log.handlers):
            h.close()
            self._file_log.removeHandler(h)

    def _need_ready(self) -> None:
        if self.status != "ready":
            raise ValueError("Sign in first.")

    # ------------------------------------------------------------ vault

    @property
    def has_vault(self) -> bool:
        return bool(self._vault())

    def _vault(self) -> dict | None:
        return self._foreign_vault or self.manifest.shared("vault")

    def _master(self) -> bytes | None:
        k = self.config["master_key"]
        return bytes.fromhex(k) if k else None

    def _key(self, key: str) -> bytes | None:
        """The master key with this id: the current one, one from before a rotation, or an open folder's."""
        if folder := self.keys.key(key):
            return folder
        master, vault = self._master(), self._vault() or {}
        if master is None or sealing.key_id(master) != vault.get("id"):
            return None
        if key == vault["id"]:
            return master
        if key not in self._old_keys:
            if (kept := next((o for o in vault.get("old", []) if o["id"] == key), None)) is None:
                return None
            self._old_keys[key] = sealing.old_key(master, kept)
        return self._old_keys[key]

    def _check_lock(self) -> None:
        v, k = self._vault(), self._master()
        self.locked = bool(v) and (k is None or sealing.key_id(k) != v["id"])

    async def vault_create(self, passphrase: str) -> None:
        self._need_ready()
        await self.pull()  # another computer may have created one already
        if self.has_vault:
            raise ValueError("This account already has a vault. Unlock it instead.")
        master = sealing.os.urandom(32)
        vault = await asyncio.to_thread(sealing.wrap, master, passphrase)
        self.config.update(master_key=master.hex(), seal_uploads=True)
        self.manifest.share("vault", vault)
        self._check_lock()
        self.log("Vault created. New uploads are sealed. Nobody can recover the passphrase, so write it down.")

    async def vault_unlock(self, passphrase: str) -> None:
        if not (vault := self._vault()):
            raise ValueError("There is no vault to unlock.")
        master = await asyncio.to_thread(sealing.unwrap, vault, passphrase)
        self._opened(master)
        self.spawn(self.exchange(), "Sync failed")

    async def vault_change(self, old: str, new: str) -> None:
        if not (vault := self._vault()) or self.locked:
            raise ValueError("Unlock the vault first.")
        master = await asyncio.to_thread(sealing.unwrap, vault, old)
        await self._rewrap(master, new)
        self.log("Vault passphrase changed.")

    def _opened(self, master: bytes) -> None:
        self.config.update(master_key=master.hex(), seal_uploads=self.manifest.local("seal_choice", True))
        self._foreign_vault = None
        self.locked, self.touched = False, time.monotonic()
        self.manifest.enlist()
        self.log("Vault unlocked on this computer.")

    async def _rewrap(self, master: bytes, passphrase: str) -> None:
        was = self._vault() or {}
        new = await asyncio.to_thread(sealing.wrap, master, passphrase)
        self.manifest.share("vault", new | {k: was[k] for k in ("recovery", "old", "keys") if k in was})

    async def vault_lock(self) -> None:
        """Forget the key on this computer until the passphrase is entered again."""
        if not self.has_vault or self.locked:
            raise ValueError("There is no open vault to lock.")
        if any(t.state == "active" for t in self.transfers.values()) or self.drive.unsaved():
            raise ValueError("Files are still moving. Lock the vault when they are done.")
        if self.manifest.local("dirty") and not self.offline:
            with suppress(Exception):  # it is saved here and goes out after unlocking
                async with asyncio.timeout(20):
                    await self.exchange()
        self.manifest.set_local("seal_choice", self.config["seal_uploads"])
        self.config.update(master_key=None)
        self.keys.open.clear()
        self.keys.aside.clear()
        self._old_keys.clear()
        self.cache.clear()
        self._check_lock()
        self.log("Vault locked.")

    async def vault_recovery_key(self, passphrase: str) -> str:
        """A new recovery key; an earlier one stops working."""
        if not (vault := self._vault()) or self.locked:
            raise ValueError("Unlock the vault first.")
        master = await asyncio.to_thread(sealing.unwrap, vault, passphrase)
        text, stored = sealing.recovery_key(master)
        self.manifest.share("vault", vault | {"recovery": stored})
        self.log("A recovery key was made for the vault. Any earlier one no longer works.")
        return text

    async def vault_recover(self, key: str, passphrase: str) -> None:
        if not (vault := self._vault()):
            raise ValueError("There is no vault to unlock.")
        master = sealing.recover(vault, key)
        if len(passphrase) < sealing.MIN_PASSPHRASE:
            raise ValueError(f"Use at least {sealing.MIN_PASSPHRASE} characters for the new passphrase.")
        self._opened(master)
        await self.pull()  # the newest list first, so ours is based on it
        await self._rewrap(master, passphrase)
        self.log("The vault was opened with the recovery key and has a new passphrase.")

    async def vault_rotate(self, passphrase: str) -> None:
        """Replace the master key. Earlier ones stay in the vault, sealed with the new one, so everything stays readable
        while files are sealed again in the background."""
        self._check_writable()
        await self.exchange()
        if not (vault := self._vault()) or self.locked:
            raise ValueError("Unlock the vault first.")
        old = await asyncio.to_thread(sealing.unwrap, vault, passphrase)
        new = sealing.os.urandom(32)
        ring = [old, *(self._key(o["id"]) for o in vault.get("old", []))]
        after = await asyncio.to_thread(sealing.wrap, new, passphrase)
        after["old"] = [sealing.keep_old(new, k) for k in ring]
        self.config.update(master_key=new.hex())
        self.manifest.share("vault", after)
        self._check_lock()
        try:
            await self.exchange()
        except Exception:  # nobody else has seen the new key: go back, so two computers cannot change it at once
            self.config.update(master_key=old.hex())
            self.manifest.share("vault", vault)
            self._check_lock()
            raise
        self.log("The vault has a new key. Files are sealed again with it in the background. Make a new recovery key, and add Windows Hello and security keys again; the old ones no longer work.")
        self._due["reseal"] = time.monotonic() + 5

    async def reseal(self) -> None:
        """Send what an earlier key sealed again. One file at a time and only while nothing else moves; a restart
        continues where it stopped, because each finished file already counts."""
        self.keys.tidy()
        todo = self.keys.due() if self.status == "ready" and not self.locked else []
        self.manifest.set_local("reseal_left", len(todo))
        if not todo or self._needs_attention() or self.config["read_only"] or not self.in_hours():
            return
        try:
            for i, (n, key, folder) in enumerate(todo):
                path = self.manifest.path_of(n)
                self.resealing = {"done": i, "total": len(todo), "name": n.name}
                t = Transfer(path, "reseal", n.size)
                self.transfers[t.id] = t

                def progress(done: int, t=t) -> None:
                    t.done = done
                    self.emit()
                try:
                    fresh = await self.cargo.stow(self.cargo.fetch(n.parts, 0, n.size), n.size, path, n.parts[0]["c"], key, progress,
                                                  mtime=n.mtime, held=t.held, landed=lambda parts, t=t, path=path: self._land(t.id, path, parts))
                    unused = self.manifest.share_parts(Node(n.id, "", n.name, "f", parts=fresh), n, self.keys.within(folder))
                    self._settle(t.id, keep=False)
                    self.cargo.index.add(fresh)
                    self._purged(unused + self.manifest.unused(fresh))  # the latter when the file changed meanwhile
                finally:
                    del self.transfers[t.id]
                self.manifest.set_local("reseal_left", len(todo) - i - 1)
                if self._needs_attention() or not self.in_hours():
                    return
            self.log(f"{len(todo)} file(s) are now sealed with the key they should have.")
            self.keys.tidy()
        finally:
            self.resealing = None
            self.emit()

    def waits(self) -> str:
        """Why background transfers do not run now, or nothing."""
        c, p = self.config, self.power
        if c["pause_metered"] and p.get("metered"):
            return "metered"
        if c["pause_battery"] and p.get("on_battery") and (p.get("level") or 0) < c["pause_battery"]:
            return "battery"
        return "" if self._in_time() else "hours"

    def in_hours(self) -> bool:
        """Whether background transfers may run now."""
        return not self.waits()

    async def _feel(self) -> None:
        was, self.power = self.power, await asyncio.to_thread(power.status)
        if was != self.power:
            self.emit()

    def _in_time(self) -> bool:
        a, b, now = self.config["hours_from"], self.config["hours_to"], time.strftime("%H:%M")
        return not a or not b or a == b or (a <= now < b if a < b else now >= a or now < b)

    async def _watch_lock(self) -> None:
        minutes, now = self.config["lock_minutes"], time.monotonic()
        self.keys.tend()
        if not self.has_vault or self.locked or not (minutes or self.config["lock_with_screen"]):
            return
        if any(t.state == "active" for t in self.transfers.values()):
            self.touched = now
        idle = minutes and now - self.touched > minutes * 60
        if idle or self.config["lock_with_screen"] and await asyncio.to_thread(screen_locked):
            with suppress(ValueError):  # something is still moving
                await self.vault_lock()

    def vault_seal(self, on: bool) -> None:
        if on and (not self.has_vault or self.locked):
            raise ValueError("Unlock the vault first.")
        self.config.update(seal_uploads=on)
        self.emit()

    # ------------------------------------------------------------ exchanging the manifest

    def _pack(self) -> bytes:
        body = gzip.compress(json.dumps(self.manifest.export(), separators=(",", ":")).encode(), 6)
        vault = self._vault()
        if vault:
            body = sealing.seal_blob(self._master(), body)
        return MAGIC + json.dumps({"sealed": bool(vault), "vault": vault}).encode() + b"\n" + body

    def open_list(self, raw: bytes, passphrase: str) -> tuple[dict, bytes | None]:
        """Read a list that may belong to another account, with the passphrase of its vault. Slow, so not on the loop."""
        if not raw.startswith(MAGIC):
            raise ValueError("The saved file list is not in a format this version understands.")
        head, _, body = raw[len(MAGIC):].partition(b"\n")
        info, master = json.loads(head), None
        if info["sealed"]:
            if not passphrase:
                raise ValueError("The list is sealed. Enter the passphrase of its vault.")
            master = sealing.unwrap(info["vault"], passphrase)
            body = sealing.open_blob(master, body)
        return json.loads(gzip.decompress(body)), master

    def _unpack(self, raw: bytes) -> dict | None:
        """None when it is sealed and we cannot open it."""
        if not raw.startswith(MAGIC):
            raise ValueError("The saved file list is not in a format this version understands.")
        head, _, body = raw[len(MAGIC):].partition(b"\n")
        info = json.loads(head)
        if info["sealed"]:
            master = self._master()
            if master is None or sealing.key_id(master) != info["vault"]["id"]:
                master = self._key(info["vault"]["id"])
            if master is None:
                self._foreign_vault = info["vault"]
                return None
            self._foreign_vault = None
            body = sealing.open_blob(master, body)
        try:
            return json.loads(gzip.decompress(body))
        except (EOFError, zlib.error) as e:
            raise ValueError("The saved file list is damaged.") from e

    async def pull(self) -> bool:
        """Merge every snapshot we have not seen. Returns True if others lack something we have."""
        async with self._exchange:
            return await self._pull()

    async def _pull(self) -> bool:
        seen = self.manifest.local("snapshot", 0)
        behind = False
        for msg in await self.carrier.snapshots(seen):
            raw, i = bytearray(), 0
            while True:
                chunk = await self.carrier.block("hold", msg, i)
                raw += chunk
                i += 1
                if len(chunk) < sealing.BLOCK:
                    break
            data = self._unpack(bytes(raw))
            if data is None:
                if not self.locked:
                    self.log("The file list is sealed. Enter the vault passphrase to open it.")
                self._check_lock()
                self.emit()
                return False
            changed, behind = self.manifest.merge(data)  # for `behind`, only the newest snapshot counts
            self.manifest.set_local("snapshot", msg)
            self.manifest.set_local("merged", [*self.manifest.local("merged", []), msg])
            if changed:
                self._gather()
                self.revision += 1
                self._reindex()
                self.log("Changes from another computer arrived.")
        self._check_lock()
        self.sync_error = ""
        self.manifest.set_local("synced_at", time.time())
        if behind:
            self._changed()
        self.emit()
        return behind

    async def rebuild(self, only_look: bool = False) -> dict:
        """Put the list together again from the messages themselves. Only adds files; existing ones stay as they are."""
        self._check_writable()
        await self._joined()
        if self.offline:
            raise OSError(NO_INTERNET)
        masters = [m for m in [self._master(), *(self._key(o["id"]) for o in (self._vault() or {}).get("old", [])), *self.keys.open.values()] if m]
        async with self._exchange, self._chores_lock:
            for msg in await self.carrier.snapshots(self.manifest.local("snapshot", 0)):  # unreadable, or we would have it
                self.manifest.set_local("snapshot", msg)
            if not only_look and self.manifest.files():
                self.history.save(always=True)
            known, found, skipped, lost = self.manifest.every_ref(), 0, 0, []
            chats = ["hold", *(c.chat for c in await self.carrier.chats() if c.kind == "channel" and c.mine and c.private),
                     *(f"{s}:hold" for s in (self.fleet.stores if self.fleet else {}) if s != "main")]
            for chat in chats:
                async for path, size, parts, mtime in rebuild.files(self.cargo, chat, masters, known):
                    ids = {p["m"] for p in parts}
                    if len(await self.carrier.exists(chat, list(ids))) < len(ids):
                        skipped += 1
                        continue
                    if only_look:
                        lost.append({"path": path, "size": size})
                        continue
                    folder, _, name = ("/" + "/".join(split(path))).rpartition("/")
                    if (n := self.manifest.find(f"{folder}/{name}")) and (n.is_dir or not n.id.startswith("r-")):
                        name = self.manifest.free_name(self.manifest.mkdirs(folder).id, name)
                    self.manifest.mkdirs(folder)
                    self.manifest.put(f"{folder}/{name}", size, parts, mtime, f"r-{uuid.uuid4().hex}")
                    found += 1
        if only_look:
            return {"lost": lost[:500], "count": len(lost), "bytes": sum(x["size"] for x in lost), "incomplete": skipped}
        self._reindex()
        self.log(f"{found} file(s) were found again on Telegram." + (f" {skipped} were incomplete." if skipped else ""))
        return {"found": found, "incomplete": skipped}

    async def exchange(self) -> None:
        """Pull, then publish our state if it holds anything new. Never publishes without pulling first."""
        self._need_ready()
        async with self._exchange:
            try:
                await self._pull()
                if self.locked or self.frozen or not self.manifest.local("dirty"):
                    return
                self.manifest.set_local("dirty", False)
                try:
                    data = self._pack()

                    async def once() -> AsyncIterator[bytes]:
                        yield data
                    old = self.manifest.local("snapshot", 0)
                    msg = await self.carrier.put("hold", SNAPSHOT, MARK, len(data), once())
                except BaseException:
                    self.manifest.set_local("dirty", True)
                    raise
                # A snapshot that landed between our pull and our put has a lower id than ours:
                # look for it before moving past it.
                late = [i for i in await self.carrier.snapshots(old) if i < msg]
                if late:
                    self.manifest.set_local("dirty", True)
                    self._due["push"] = time.monotonic() + 1
                    return
                merged = self.manifest.local("merged", [])
                self.manifest.set_local("snapshot", msg)
                self.manifest.set_local("merged", [msg])
                self.manifest.set_local("synced_at", time.time())
                self.emit()
                try:  # tidying: the new snapshot contains everything the merged ones did
                    await self.carrier.pin(msg)
                    if merged:
                        await self.carrier.delete("hold", merged)
                except SignedOut:
                    raise
                except Exception as e:  # noqa: BLE001
                    self.fail("Could not tidy old file lists", e)
            except (OSError, ValueError) as e:
                self.sync_error = str(e) or type(e).__name__
                raise

    # ------------------------------------------------------------ chores

    async def _run_chores(self) -> None:
        plan = {"push": (self.exchange, 0, "Sync failed"), "pull": (self.pull, PULL_EVERY, "Sync failed"),
                "tend": (self.harbor.tend_folders, TEND_EVERY, "Could not update channel folders"),
                "check": (self.harbor.notice_deletions, CHECK_EVERY, "Could not check for deleted messages"),
                "sweep": (self.sweep, SWEEP_EVERY, "Could not clean up"),
                "scrub": (self.scrub, SCRUB_EVERY, "Could not check stored files"),
                "reseal": (self.reseal, RESEAL_EVERY, "Could not seal files with the new key"),
                "lists": (self.history.tend, LISTS_EVERY, "Could not save a copy of the file list"),
                "read": (self.library.tend, READ_EVERY, "Could not read files for search"),
                "power": (self._feel, POWER_EVERY, "Could not ask for the battery"),
                "day": (self.notices.keep_day, 60, "Could not note the traffic"),
                "sort": (self._sort, SORT_EVERY, "Could not sort files"),
                "keep": (self.offline_files.tend, OFFLINE_EVERY, "Could not keep files on this computer"),
                "resume": (self._resume_copy, 0, "Could not continue saving files"),
                "fleet": (self._tend_fleet, 60, "Could not look after the other storages"),
                "lan": (self.lan.tend, LOOK_EVERY, "Could not use the local network"),
                "sync": (self.syncs.tend, SYNC_EVERY, "Could not sync a folder"),
                "icons": (self.icons.tend, 2, "Could not mark icons in File Explorer"),
                "update": (self.updates.tend, 86400, "Could not look for a new version"),
                "drive": (self.drive.tend, 5, "Could not mount the drive"),
                "outbox": (self.outbox.tend, 20, "Could not send files that were left"),
                "lock": (self._watch_lock, WATCH_LOCK, "Could not lock the vault")}
        apart = {"read", "drive", "outbox", "power", "keep", "lock", "lists", "reseal", "fleet", "sync", "lan", "update", "icons"}  # may take long, or must not wait for something that does
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            for name, (fn, every, what) in plan.items():
                if self._due.get(name, float("inf")) > now or (self.locked and name != "pull"):
                    continue
                self._due[name] = now + every if every else float("inf")
                if name in apart:
                    if name not in self._apart or self._apart[name].done():
                        self._apart[name] = self.spawn(fn(), what)
                    continue
                if self.offline and name != "pull":
                    self._due[name] = now + RETRY_OFFLINE
                    continue
                try:
                    async with self._chores_lock:
                        await fn()
                    if self.offline and name == "pull":
                        self.offline = False
                        self.log("Connected to Telegram again.")
                except SignedOut as e:
                    self.spawn(self._dropped(str(e)), "Sign-out failed")
                    return
                except (ConnectionError, TimeoutError) as e:
                    if not self.offline:
                        self.log(f"The connection to Telegram is gone ({e or type(e).__name__}). Trying again until it is back.", error=True)
                    self.offline = True
                    self._due[name] = time.monotonic() + RETRY_OFFLINE
                    self.emit()
                except Exception as e:  # noqa: BLE001
                    self.fail(what, e)
                    self._due[name] = time.monotonic() + max(every, 60)
            self.notices.tick()
            self.cache.forget()
            self.backups.watch()
            await self.backups.notice_sticks()
            if self.backups.due() and self.in_hours() and not (self.offline or self._needs_attention() or self.config["read_only"]):
                self.spawn(self.backups.run(), "Backup failed")
            if self.config["import_auto"] and not self.locked and not self.offline and self.harbor.sources() and time.time() >= self.next_import():
                if not self.importing:
                    self.start_import()

    def next_import(self) -> float:
        last = max(self.manifest.local("imported_at", 0), self.manifest.local("import_tried", 0))
        if self.config["import_mode"] == "daily":
            h, m = map(int, self.config["import_time"].split(":"))
            slot = datetime.fromtimestamp(last or time.time() - 86400).replace(hour=h, minute=m, second=0, microsecond=0)
            if slot.timestamp() <= (last or time.time() - 86400):
                slot += timedelta(days=1)
            return slot.timestamp()
        return last + self.config["import_minutes"] * 60

    def start_import(self) -> None:
        self._need_ready()
        if self.importing:
            return
        self.importing = {"title": "", "count": 0}
        self.manifest.set_local("import_tried", time.time())

        def report(title: str, n: int) -> None:
            self.importing = {"title": title, "count": n}
            self.emit()

        async def run() -> None:
            try:
                async with self._chores_lock:
                    n = await self.harbor.run_imports(report)
                self.log(f"Import finished: {n} new file(s).")
            finally:
                self.importing = None
                self.emit()
        self.spawn(run(), "Import failed")

    def _land(self, key: str, path: str, parts: list[dict]) -> None:
        """Remember what arrived of an unfinished upload. If it breaks off, or this computer does, sending the file again
        continues after these messages."""
        flight = self.manifest.local("flight", {})
        flight.setdefault(key, {"path": path, "at": time.time(), "parts": []})["parts"] += parts
        self.manifest.set_local("flight", flight)

    def _settle(self, key: str, keep: bool) -> list[dict]:
        """An upload ended. `keep` leaves its messages for the next try."""
        flight = self.manifest.local("flight", {})
        if key not in flight or keep:
            return []
        parts = flight.pop(key)["parts"]
        self.manifest.set_local("flight", flight)
        return parts

    def discard(self, parts: list[dict], delay: float = 0) -> None:
        """Queue stored messages for deletion. Only messages VaultMesh itself sent are ever deleted."""
        mine = [[p["c"], p["m"], time.time() + delay] for p in parts if p.get("o")]
        if mine:
            self.manifest.set_local("discard", self.manifest.local("discard", []) + mine)

    async def sweep(self) -> None:
        """Expire old trash and delete messages nothing refers to any more."""
        self._need_ready()
        await self.pull()
        if self.locked or self.frozen:  # the trash may hold the only good versions
            return
        self._purged(self.manifest.purge(retention.due(self.manifest, self.config["trash_days"])), self.config["restore_days"] * 86400)
        for key, f in self.manifest.local("flight", {}).items():
            if key not in self.transfers and f["at"] < time.time() - FLIGHT_KEPT:
                self.discard(self._settle(key, keep=False))
        queue, now = self.manifest.local("discard", []), time.time()
        used = self.manifest.live_refs() | {ref(p) for f in self.manifest.local("flight", {}).values() for p in f["parts"]}
        held = set().union(*(t.held for t in self.transfers.values()))  # an upload in progress shares blocks with these
        ready = [q for q in queue if q[2] <= now and (q[0], q[1]) not in held]
        groups: dict[str, list[int]] = {}
        for c, m, _ in ready:
            if (c, m) not in used:
                groups.setdefault(c, []).append(m)
        failed = set()
        self.cargo.index.drop({(c, m) for c, ids in groups.items() for m in ids})
        for chat, ids in groups.items():
            try:
                await self.carrier.delete(chat, ids)
            except Exception as e:  # noqa: BLE001
                failed.add(chat)
                self.fail("Could not delete old messages, will retry", e)
        done = [q for q in ready if q[0] not in failed]
        self.manifest.set_local("discard", [q for q in self.manifest.local("discard", []) if q not in done])

    def _purged(self, parts: list[dict], keep: float = 0) -> None:
        """Another computer may have just stored a file that shares blocks with these, so wait until it could say so."""
        self.discard(parts, delay=max(keep, GRACE if self.manifest.shared_with_others() else 0))

    async def empty_trash(self, node_id: str | None = None) -> None:
        self._purged(self.manifest.empty_trash(node_id))
        await self.sweep()

    # ------------------------------------------------------------ transfers

    def _check_writable(self) -> None:
        self._need_ready()
        if self.locked:
            raise Locked("Unlock the vault before changing files.")
        if self.frozen:
            raise Frozen("Changes are on hold because many files were altered at once. Open VaultMesh to review them.")
        if self.config["read_only"]:
            raise Frozen("Read-only mode is on. Turn it off in Settings to change files.")

    async def receive(self, path: str, source: AsyncIterator[bytes], total: int | None, mtime: float | None = None,
                      level: int = 0, background: bool = False):
        """Store a file at `path`. It appears on the drive only once Telegram has all of it."""
        self._check_writable()
        await self._joined()
        self._check_writable()
        if self.offline and total != 0 and not (self.fleet and self.fleet.place(path, total) != "hold"):
            raise OSError(NO_INTERNET)
        self.touched = time.monotonic()
        path = "/" + "/".join(split(path))
        if self._refused.pop(path, 0) > time.time():
            raise Cancelled("This upload was cancelled.")
        parent = path.rsplit("/", 1)[0]
        if path == "/":
            raise WrongKind("That is not a file name.")
        if (there := self.manifest.find(path)) and there.is_dir:
            raise WrongKind(f"{path} is a folder.")
        if parent and self.manifest.find(parent) is None:
            self.manifest.mkdirs(parent)  # some clients send the file before its folder
        if total == 0:
            return self.manifest.put(path, 0, [], mtime)
        seal = self.keys.sealing_for(path)
        for old in [k for k, v in self.transfers.items() if v.path == path and v.state == "failed"]:
            del self.transfers[old]
        head = bytearray()
        t = Transfer(path, "up", total, level=level, background=background)
        self.transfers[t.id] = t

        def progress(n: int) -> None:
            t.done = n
            self.emit()

        async def work() -> list[dict]:
            chat = await self.harbor.chat_for(path)
            if chat == "hold" and self.fleet:
                chat = self.fleet.place(path, total)
            return await self.cargo.stow(self._paced(sampled(source, head), t), total, path, chat, seal, progress,
                                         mtime=mtime or time.time(), share=self.config["share_blocks"], held=t.held,
                                         landed=lambda parts: self._land(t.id, path, parts), confirmed=self._confirmed.get())

        t.task = asyncio.create_task(work())
        self.emit()
        try:
            parts = await t.task
        except asyncio.CancelledError:
            self.transfers.pop(t.id, None)
            self.emit()
            if t.task.cancelled() and t.state == "cancelled":
                self.discard(self._settle(t.id, keep=False))
                self._due["sweep"] = time.monotonic()
                self._refused[path] = time.time() + 20  # the mount retries once; refuse that retry
                self.log(f"Cancelled {path}.")
                raise Cancelled("This upload was cancelled.") from None
            t.task.cancel()
            raise
        except Exception as e:
            t.state, t.error = "failed", str(e) or type(e).__name__
            self.fail(f"Upload failed for {path}", e)
            self.notices.tell("upload", ok=False, path=path)
            raise
        size = sum(p["n"] for p in parts)
        try:
            node = self.manifest.put(path, size, parts, mtime)
        except Exception:
            self.discard(self._settle(t.id, keep=False))
            raise
        finally:
            del self.transfers[t.id]
        self._settle(t.id, keep=False)
        self.cargo.index.add(parts)
        self._inspect(node, path, bytes(head), replaced=there is not None and node.id == there.id)
        if not background:
            self.notices.tell("upload", bytes=size, ok=True, path=path, name=node.name)
        secs = max(time.time() - t.started, 0.01)
        self.log(f"Stored {path} ({size / 1048576:.1f} MB, {size / 1048576 / secs:.1f} MB/s).")
        return node

    @asynccontextmanager
    async def together(self, files: list[tuple[str, str | bytes, int, float]]):
        """Many small files, (path, contents or where they are, size, mtime), go out in shared messages first. Inside the block they are stored
        the ordinary way, which finds their contents and sends nothing. A message for each would take a second or more."""
        try:
            self._check_writable()
        except Locked:
            # Let the normal per-file path report why the backup or sync must wait.
            yield
            return
        groups: dict[tuple, list] = {}
        small = [f for f in files if 0 < f[2] < chunks.LEAST]
        if self.config["share_blocks"] and len(small) >= PACK_FROM and not self.offline:
            for f in small:
                with suppress(Locked):
                    seal = self.keys.sealing_for(f[0])
                    chat = await self.harbor.chat_for(f[0])
                    if chat == "hold" and self.fleet:
                        chat = self.fleet.place(f[0], f[2])
                    groups.setdefault((chat, seal), []).append(f)
        packs: list[tuple[str, list[dict]]] = []
        t = Transfer("/" + small[0][0].strip("/") if small else "", "pack", None, level=-1, background=True)
        known = set()

        def contents(full: str, size: int) -> bytes | None:
            try:
                with open(full, "rb") as f:
                    data = f.read(size + 1)
                return data if len(data) == size else None  # it is being written; its own turn comes
            except OSError:
                return None
        try:
            for (chat, seal), rows in groups.items():
                master = seal if isinstance(seal, bytes) else self._master() if seal else None
                key, batch, held = sealing.key_id(master) if master else "", [], 0
                for i, (path, full, size, mtime) in enumerate(rows):
                    data = full if isinstance(full, bytes) else await asyncio.to_thread(contents, full, size)
                    if data is not None:
                        mark = (chunks.digest(data), size, chat, key)
                        if mark not in known and not self.cargo.index.find(*mark):
                            known.add(mark)
                            batch.append((path, data, mtime))
                            held += size
                    if batch and (held >= PACK_SIZE or len(batch) >= PACK_FILES or i == len(rows) - 1):
                        if len(batch) >= PACK_FROM:
                            await self.gate(t)
                            await self._joined()
                            self._check_writable()
                            parts = await self.cargo.pack(batch, chat, seal)
                            name = uuid.uuid4().hex
                            self._land(name, batch[0][0], parts)
                            packs.append((name, parts))
                            self.cargo.index.add(parts)
                        batch, held = [], 0
            # Check each new message once for all the files it contains. Other uploads still check their own references.
            by_chat: dict[str, set] = {}
            for _, parts in packs:
                chat, msg = ref(parts[0])
                by_chat.setdefault(chat, set()).add((chat, msg))
            confirmed = set()
            for chat, refs in by_chat.items():
                await self.cargo.check_shared(chat, refs)
                confirmed.update(refs)
            token = self._confirmed.set(confirmed)
            try:
                yield
            finally:
                confirmed.clear()  # retry tasks can outlive this batch
                self._confirmed.reset(token)
        finally:
            for name, _ in packs:
                self._settle(name, keep=False)
            if packs:
                self._purged(self.manifest.unused([parts[0] for _, parts in packs]))

    async def gate(self, t: Transfer) -> None:
        """Holds a transfer while it is paused or another one goes first."""
        while t.paused or (self.paused and t.kind == "up") or (t.background and not self.in_hours()) or any(
                o.level > t.level and o.state == "active" and not o.paused and o.kind == t.kind for o in self.transfers.values()):
            await asyncio.sleep(0.2)

    async def _paced(self, source: AsyncIterator[bytes], t: Transfer) -> AsyncIterator[bytes]:
        async for chunk in source:
            await self.gate(t)
            yield chunk

    def pause(self, on: bool, transfer_id: str | None = None) -> None:
        if transfer_id is None:
            self.paused = on
        elif t := self.transfers.get(transfer_id):
            t.paused = on
        self.emit()

    def prefer(self, transfer_id: str, on: bool) -> None:
        for t in self.transfers.values():
            if t.id == transfer_id or t.level > 0:
                t.level = int(on and t.id == transfer_id)
        self.emit()

    def prioritise(self, transfer_id: str, level: int) -> None:
        if (t := self.transfers.get(transfer_id)) is None:
            raise NotFound("That transfer already finished.")
        t.level = min(1, max(-1, int(level)))
        self.emit()

    async def _sort(self) -> None:
        if not self.frozen and not self.config["read_only"] and (n := sorter.run(self.manifest)):
            self.log(f"{n} file(s) were sorted into their folders.")

    async def _resume_copy(self) -> None:
        """Continue saving files to a folder after a restart."""
        if (job := self.manifest.local("saving")) and self.manifest.find(job["path"]):
            self.save_copy(**job)

    def save_copy(self, path: str, folder: str) -> None:
        """Export files to an ordinary folder, in the background."""
        self._need_ready()
        self.manifest.need(path)
        if any(t.kind == "save" for t in self.transfers.values() if t.state == "active"):
            raise ValueError("A copy is being saved already.")
        t = Transfer(path, "save", None)
        self.transfers[t.id] = t
        self.manifest.set_local("saving", {"path": path, "folder": folder})

        async def run():
            try:
                await self.history.export(path, folder, t)
                self.manifest.set_local("saving", None)
            except Exception as e:
                t.state, t.error = "failed", str(e) or type(e).__name__
                raise
            finally:
                if t.state != "failed":
                    self.transfers.pop(t.id, None)
                self.emit()
        t.task = self.spawn(run(), "Could not save the copy")

    # ------------------------------------------------------------ watching over the files

    @property
    def frozen(self) -> list[dict]:
        """The suspicious changes that put everything on hold, or nothing."""
        return self.manifest.local("frozen", [])

    def alert(self, kind: str, path: str, text: str) -> None:
        """Something the owner should look at; stays until dismissed."""
        rest = [a for a in self.manifest.local("alerts", []) if (a["kind"], a["path"]) != (kind, path)]
        self.manifest.set_local("alerts", [*rest, {"id": uuid.uuid4().hex[:8], "at": time.time(), "kind": kind,
                                                   "path": path, "text": text}][-100:])
        self.log(text, error=True)

    def dismiss(self, alert_id: str | None = None) -> None:
        self.manifest.set_local("alerts", [a for a in self.manifest.local("alerts", []) if alert_id and a["id"] != alert_id])
        self.emit()

    def _inspect(self, node, path: str, head: bytes, replaced: bool) -> None:
        if not any("s" in p for p in node.parts) and (what := secret_in(path, head)):
            self.alert("secret", path, f"{path} looks like {what} and is stored on Telegram unsealed.")
        if replaced and looks_encrypted(path, head):
            version = next((v.id for v in self.manifest.versions(node.id)), None)
            self._suspect(node.id, path, version)

    def move(self, src: str, dst: str, overwrite: bool = True):
        """A move made by a program through the drive."""
        node = self.manifest.move(src, dst, overwrite)
        if not node.is_dir and suspicious_rename(src, dst):
            self._suspect(node.id, src, None)
        return node

    def _suspect(self, node_id: str, was: str, version: str | None) -> None:
        if self.surge.add(node_id, was, version) and not self.frozen:
            self.manifest.set_local("frozen", self.surge.events)
            self.log(f"{len(self.surge.events)} files were altered in a way ransomware does. Changes and syncing are on hold.",
                     error=True)

    def thaw(self, undo: bool) -> int:
        """End the hold, putting the altered files back first if asked. Returns how many were put back."""
        events, back = self.frozen, set()
        for e in reversed(events if undo else []):
            n = self.manifest.by_id(e["id"])
            if n is None or n.dead:
                continue
            with suppress(NotFound):  # one lost version must not keep the others from coming back
                if e["version"]:
                    self.manifest.revert(n.id, e["version"])
                    n = self.manifest.by_id(e["id"])
                here = self.manifest.path_of(n)
                if here != e["was"]:
                    folder, _, name = e["was"].rpartition("/")
                    name = self.manifest.free_name(self.manifest.mkdirs(folder).id, name)
                    self.manifest.move(here, f"{folder}/{name}", overwrite=False)
                back.add(n.id)
        self.manifest.set_local("frozen", [])
        self.surge.events = []
        self.log(f"Changes are allowed again. {len(back)} file(s) were put back." if undo else "Changes are allowed again.")
        return len(back)

    async def verify(self, paths: list[str]) -> dict:
        """Download files and compare them with their fingerprints."""
        self._need_ready()
        nodes = {f.id: f for p in paths for f in self.manifest.subtree(self.manifest.need(p)) if not f.is_dir}
        damaged, unknown = [], 0
        for n in nodes.values():
            results = [await self._verify_part(p, [n]) for p in n.parts]
            if False in results:
                damaged.append(self.manifest.path_of(n))
            elif None in results:
                unknown += 1
        return {"checked": len(nodes) - unknown, "unknown": unknown, "damaged": damaged}

    async def _verify_part(self, part: dict, users: list) -> bool | None:
        try:
            ok = await self.cargo.verify(part)
        except Gone:
            ok = False
        if ok is False and self.fleet and await self.fleet.heal((part["c"], part["m"])):
            ok = True
        if ok is not None:
            seen = self.manifest.local("checked", {})
            seen[_mark(part)] = time.time()
            self.manifest.set_local("checked", seen)
        if ok is False:
            for n in users:
                path = self.manifest.path_of(n)
                more = " An earlier version is available." if self.manifest.versions(n.id) else ""
                self.alert("damaged", path, f"{path} is damaged or missing on Telegram.{more}")
        return ok

    async def scrub(self) -> None:
        """Check the stored parts that were checked longest ago, within the daily allowance."""
        daily, now = self.config["scrub_mb_day"] << 20, time.time()
        purse = self.manifest.local("scrub", {"at": now, "left": daily / 24})
        left = min(purse["left"] + daily * (now - purse["at"]) / 86400, max(daily, 2 << 30))
        self.manifest.set_local("scrub", {"at": now, "left": left})
        if not daily or self._needs_attention() or not self.in_hours():
            return
        users: dict[str, list] = {}
        parts: dict[str, dict] = {}
        for n in self.manifest.files():
            for p in n.parts:
                if "h" in p or "s" in p or "b" in p:
                    users.setdefault(_mark(p), []).append(n)
                    parts[_mark(p)] = p
        seen = self.manifest.local("checked", {})
        seen = {k: v for k, v in seen.items() if k in parts}
        self.manifest.set_local("checked", seen)
        for r in sorted(parts, key=lambda r: (seen.get(r, 0), r)):
            if parts[r]["n"] > left or seen.get(r, 0) > now - 86400:
                break  # a big part waits until enough allowance has built up
            await self._verify_part(parts[r], users[r])
            left -= parts[r]["n"]
            self.manifest.set_local("scrub", {"at": now, "left": left})
        self.manifest.set_local("scrubbed_at", time.time())
        self.emit()

    def _needs_attention(self) -> bool:
        return self.locked or bool(self.frozen) or bool(self.transfers)

    async def merge_duplicates(self) -> dict:
        """Keep one stored copy of equal files. The copy that stays is downloaded and checked first."""
        self._check_writable()
        merged = freed = 0
        for group in self.manifest.duplicates():
            keep = next((n for n in group if all(p.get("o") for p in n.parts)), None)
            if keep is None:
                continue
            same = [n for n in group if n is not keep and all(p.get("o") for p in n.parts)
                    and {p["c"] for p in n.parts} == {p["c"] for p in keep.parts}]
            if not same or not all([await self._verify_part(p, [keep]) for p in keep.parts]):
                continue
            for n in same:
                now_there = self.manifest.by_id(n.id)
                kept = self.manifest.by_id(keep.id)
                if now_there.parts != n.parts or kept.parts != keep.parts or kept.purged:  # changed while we were checking
                    continue
                unused = self.manifest.share_parts(keep, n)
                self.discard(unused)
                merged, freed = merged + 1, freed + sum(p["n"] for p in unused)
        self.log(f"Merged {merged} duplicate(s), {freed / 1048576:.1f} MB freed on Telegram.")
        return {"merged": merged, "freed": freed}

    def _seen(self, node) -> str:
        return hashlib.sha256(repr(content(node)).encode()).hexdigest()

    async def film(self, node) -> dict:
        """Streams inside a film, and which of its subtitles are ready."""
        if not media.available():
            return {"subtitles": [], "audio": [], "video": [], "quick": False}
        name = "tracks2:" + self._seen(node)
        if (about := self.keys.shelf(node).get(name)) is None:
            about = await asyncio.to_thread(media.tracks, StoredFile(self, node, asyncio.get_running_loop(), 256 << 10))
            self.keys.shelf(node).put(name, about)
        for s in about["subtitles"]:
            s["ready"] = self.keys.shelf(node).get(f"subs:{self._seen(node)}:{s['index']}") is not None
        return about

    async def film_pictures(self, node, many: int = 24) -> list[dict]:
        """Small pictures spread over a film, made once."""
        name = f"strip:{self._seen(node)}"
        if (have := self.keys.shelf(node).get(name)) is None:
            seconds = (await self.film(node)).get("seconds", 0)
            if not seconds:
                return []
            times = [round(seconds * (i + 0.5) / many, 2) for i in range(many)]
            shots = await asyncio.to_thread(frames.pictures, StoredFile(self, node, asyncio.get_running_loop(), 512 << 10), times, 200)
            have = [{"at": t, "jpeg": base64.b64encode(p).decode()} for t, p in zip(times, shots, strict=True) if p]
            self.keys.shelf(node).put(name, have)
        return have

    async def film_with_sound(self, node, track: int, start: float) -> AsyncIterator[bytes]:
        """The film with another sound track, or with one a browser cannot play converted, as a stream from `start`."""
        loop, queue, stopped = asyncio.get_running_loop(), asyncio.Queue(16), threading.Event()

        class Sink:
            def write(self, data) -> int:
                if stopped.is_set():
                    raise InterruptedError
                asyncio.run_coroutine_threadsafe(queue.put(bytes(data)), loop).result(600)
                return len(data)

        async def work() -> None:
            try:
                await asyncio.to_thread(frames.remux, StoredFile(self, node, loop, 4 << 20), Sink(), track, start)
                await queue.put(None)
            except Exception as e:  # noqa: BLE001
                if not stopped.is_set():
                    await queue.put(e)
        job = asyncio.create_task(work())
        try:
            while (item := await queue.get()) is not None:
                if isinstance(item, Exception):
                    raise OSError(f"The film could not be read: {item}") from item
                yield item
        finally:
            stopped.set()
            while not job.done():  # the thread may be waiting for room
                while not queue.empty():
                    queue.get_nowait()
                await asyncio.sleep(0.05)

    def note_opened(self, node) -> None:
        """Somebody opened a file. The start of what probably comes next is fetched, so it opens at once."""
        log = [*self.manifest.local("opened", []), [node.id, node.parent, time.time()]][-600:]
        self.manifest.set_local("opened", log)
        if not self.config["foresee"] or self.waits() or self.offline or (self._foreseeing and not self._foreseeing.done()):
            return
        near = [n.id for n in sorted(self.manifest.children(node.parent), key=lambda n: natural(n.name)) if not n.is_dir]
        at = near.index(node.id) if node.id in near else 0
        guesses = foresight.predict(log, near[max(0, at - 40):at + 40], limit=3)

        async def fetch() -> None:
            await asyncio.sleep(1)  # what was opened goes first
            for g in guesses:
                n = self.manifest.by_id(g["id"])
                if g["confidence"] >= 0.4 and n and not n.dead and n.parts and not self.locked:
                    self.cargo.warm(n.parts, 0, min(n.size, FORESEEN))
        self._foreseeing = self.spawn(fetch(), "Could not fetch ahead")

    async def film_subtitles(self, node) -> None:
        """Take every text subtitle out of a film, once."""
        wanted = [s["index"] for s in (await self.film(node))["subtitles"] if s["text"] and not s["ready"]]
        if not wanted or any(t.kind == "subs" and t.path == self.manifest.path_of(node) for t in self.transfers.values()):
            return
        t, file = Transfer(self.manifest.path_of(node), "subs", node.size), StoredFile(self, node, asyncio.get_running_loop(), 4 << 20)
        self.transfers[t.id] = t

        async def follow() -> None:
            while True:
                await asyncio.sleep(0.5)
                t.done = file.fetched
                self.emit()

        async def run() -> None:
            follower = asyncio.create_task(follow())
            try:
                for index, text in (await asyncio.to_thread(media.subtitles, file, wanted, lambda: t.state == "cancelled")).items():
                    self.keys.shelf(node).put(f"subs:{self._seen(node)}:{index}", text)
            except InterruptedError:
                pass
            finally:
                follower.cancel()
                self.transfers.pop(t.id, None)
                self.emit()
        self.spawn(run(), f"Could not read the subtitles of {node.name}")

    def cancel_kind(self, t: Transfer) -> bool:
        """Some work ends itself when told."""
        if t.kind == "subs":
            t.state = "cancelled"
        return t.kind == "subs"

    def _set_limits(self) -> None:
        if self.cargo:
            self.cargo.up.set(self.config["up_limit_kb"] << 10)
            self.cargo.down.set(self.config["down_limit_kb"] << 10)

    def cancel(self, transfer_id: str) -> None:
        t = self.transfers.get(transfer_id)
        if t is None:
            raise NotFound("That transfer already finished.")
        if t.state == "failed":
            del self.transfers[transfer_id]
        elif self.cancel_kind(t):
            pass
        elif t.task:
            t.state = "cancelled"
            t.task.cancel()
            if t.kind == "save":
                self.manifest.set_local("saving", None)
            self.spawn(self.drive.forget(t.path), "Could not drop the queued copy")
        self.emit()

    async def read(self, node, start: int, end: int) -> AsyncIterator[bytes]:
        self._need_ready()
        self.touched = time.monotonic()
        t = Transfer(self.manifest.path_of(node), "down", end - start)
        try:
            async for data in self.cargo.fetch(node.parts, start, end):
                t.done += len(data)
                if t.done >= 8 << 20:  # peeks for icons and thumbnails are not worth showing
                    self.transfers[t.id] = t
                    self.emit()
                yield data
        finally:
            if self.transfers.pop(t.id, None):
                self.emit()

    # ------------------------------------------------------------ settings

    async def configure(self, values: dict) -> None:
        checks = {
            "folder_channels": bool, "read_files": bool, "pause_metered": bool, "pause_battery": lambda v: min(100, max(0, int(v))), "send_menu": bool, "foresee": bool, "update_auto": bool, "update_from": updates.valid_source, "language": lambda v: v if v in ("", "hi") else "", "lan": bool, "phone": bool, "lan_name": lambda v: str(v).strip()[:60], "auto_mount": bool, "import_auto": bool, "start_hidden": bool, "privacy": bool,
            "read_only": bool, "up_limit_kb": lambda v: min(1 << 20, max(0, int(v))),
            "down_limit_kb": lambda v: min(1 << 20, max(0, int(v))), "scrub_mb_day": lambda v: min(102400, max(0, int(v))),
            "label": lambda v: safe_name(str(v), "Personal Storage")[:32],
            "letter": lambda v: _one_of(str(v).upper()[:1], "DEFGHIJKLMNOPQRSTUVWXYZ"),
            "write_mode": lambda v: _one_of(v, ("direct", "cache")),
            "import_mode": lambda v: _one_of(v, ("interval", "daily")),
            "write_cache_gb": lambda v: min(500, max(1, int(v))), "read_cache_mb": lambda v: min(102400, max(0, int(v))),
            "trash_days": lambda v: min(365, max(0, int(v))), "import_minutes": lambda v: min(1440, max(5, int(v))),
            "import_time": lambda v: datetime.strptime(v, "%H:%M").strftime("%H:%M"),
            "lock_minutes": lambda v: min(1440, max(0, int(v))), "lock_with_screen": bool,
            "list_backups": lambda v: min(365, max(0, int(v))), "backup_minutes": lambda v: min(1440, max(1, int(v))),
            "restore_days": lambda v: min(365, max(0, int(v))), "api_port": _port, "shortcuts": _shortcuts,
            "hours_from": _hour, "hours_to": _hour,
            "part_mb": lambda v: min(1900, max(16, int(v))), "share_blocks": bool,
            "theme": lambda v: safe_name(str(v))[:20], "cache_dir": lambda v: _folder(v),
            "mount_dir": lambda v: str(Path(v).expanduser().absolute()) if v else None,
        }
        if unknown := set(values) - set(checks):
            raise ValueError(f"Unknown setting: {', '.join(unknown)}")
        clean = {k: checks[k](v) for k, v in values.items()}
        remount = self.drive.mounted and any(
            self.config[k] != clean.get(k, self.config[k])
            for k in ("letter", "label", "mount_dir", "write_mode", "write_cache_gb", "cache_dir", "read_only"))
        if remount:
            await self.drive.unmount()  # refuses while uploads are waiting in the write cache
        self.config.update(**clean)
        if "cache_dir" in clean:
            await self.offline_files.move(self.config.cache_root / "offline")
            self.cache.clear()
            self.cache = BlockCache(self.config.cache_root / "blocks", self.config["read_cache_mb"] << 20, self._disk_key())
            if self.cargo:
                self.cargo.cache = self.cache
            self.shelf = media.Shelf(self.config.cache_root / "shelf", self._disk_key())
        if "send_menu" in clean:
            await asyncio.to_thread(shellmenu.configure, clean["send_menu"])
        if "read_files" in clean:
            if not clean["read_files"]:
                self.library.clear()
            self._due["read"] = 0
        if "read_cache_mb" in clean:
            self.cache.limit = clean["read_cache_mb"] << 20
            self.cache.shrink()
        self._set_limits()
        if self.cargo:
            self.cargo.part_size = self.config["part_mb"] << 20
        if remount:
            self.spawn(self.drive.mount(), "Could not mount the drive")
        self.emit()


async def _nothing() -> None:
    return None


def natural(name: str) -> list:
    """2 comes before 10."""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", name.casefold()) if x]


def _hour(v):
    return datetime.strptime(v, "%H:%M").strftime("%H:%M") if v else ""


def _port(v):
    if (v := int(v)) and not 1024 <= v <= 65535:
        raise ValueError("Use a port between 1024 and 65535, or 0 for any free one.")
    return v


def _shortcuts(v):
    if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(x, str) and len(k) < 40 and len(x) < 30 for k, x in v.items()):
        raise ValueError("Those shortcuts are not valid.")
    used = [x for x in v.values() if x]
    if len(used) != len(set(used)):
        raise ValueError("Two actions cannot have the same shortcut.")
    return v


def _mark(part: dict) -> str:
    """Names a stretch of a message in the record of checks."""
    return f"{part['c']}:{part['m']}" + (f":{part['at']}:{part['n']}" if "at" in part else "")


def _one_of(v, allowed):
    if not v or v not in allowed:
        raise ValueError(f"{v!r} is not a valid choice.")
    return v


def _folder(v):
    if not v:
        return None
    p = Path(v)
    if not p.is_absolute():
        raise ValueError("Give the full path of the cache folder.")
    p.mkdir(parents=True, exist_ok=True)
    return str(p)
