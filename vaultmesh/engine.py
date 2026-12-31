"""Ties it together: account, manifest exchange, transfers, background chores."""

import asyncio
import gzip
import json
import logging
import time
import traceback
import uuid
import zlib
from collections import deque
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import sealing
from .cargo import BlockCache, Cargo, Locked
from .carrier import MARK, SNAPSHOT, Gone, SignedOut
from .carrier.local import LocalCarrier
from .config import Config
from .drive import Drive
from .guard import Frozen, Surge, looks_encrypted, sampled, secret_in, suspicious_rename
from .harbor import Harbor
from .manifest import Manifest, NotFound, WrongKind, ref, safe_name, split

MAGIC = b"STOW1\n"
PULL_EVERY = 60
PUSH_DELAY = 15
TEND_EVERY = 120
CHECK_EVERY = 1800
SWEEP_EVERY = 600
SCRUB_EVERY = 900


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

    def view(self) -> dict:
        return {"id": self.id, "path": self.path, "kind": self.kind, "total": self.total, "done": self.done,
                "state": self.state, "error": self.error, "started": self.started}


class Cancelled(Exception):
    """The user cancelled this upload."""


class Engine:
    def __init__(self, root: Path, demo: bool = False):
        self.config = Config(root)
        self.demo = demo
        self.manifest = Manifest(root / "manifest.db", self.config["device"])
        self.manifest.on_change = self._changed
        self.cache = BlockCache(self.config.cache_root / "blocks", self.config["read_cache_mb"] << 20)
        self.carrier = None
        self.cargo: Cargo | None = None
        self.harbor = Harbor(self.manifest, self)
        self.drive = Drive(self)
        self.status = "signed-out"   # signed-out | connecting | qr | code | password | ready
        self.offline = False
        self.user: dict | None = None
        self.qr: dict | None = None
        self.locked = False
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
            "status": self.status, "offline": self.offline, "demo": self.demo, "user": self.user, "qr": self.qr,
            "revision": self.revision, "has_key": bool(c["api_id"] and c["api_hash"]), "stats": self.manifest.stats(),
            "drive": self.drive.view(),
            "transfers": [t.view() for t in self.transfers.values()] + self.drive.queue_view(),
            "vault": {"exists": self.has_vault, "locked": self.locked, "seal": c["seal_uploads"]},
            "sync": {"pending": bool(self.manifest.local("dirty")), "at": self.manifest.local("synced_at"),
                     "error": self.sync_error},
            "alerts": self.manifest.local("alerts", []), "frozen": len(self.frozen),
            "health": {"at": self.manifest.local("scrubbed_at"), "checked": len(self.manifest.local("checked", {}))},
            "imports": {"running": self.importing, "at": self.manifest.local("imported_at"),
                        "count": len(self.harbor.sources())},
            "settings": {k: c[k] for k in ("folder_channels", "letter", "label", "auto_mount", "write_mode",
                                           "write_cache_gb", "read_cache_mb", "trash_days", "import_auto", "import_mode",
                                           "import_minutes", "import_time", "start_hidden", "theme", "privacy", "read_only", "up_limit_kb",
                                           "down_limit_kb", "scrub_mb_day")}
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
        elif self.config["session"] and self.config["api_id"]:
            self._login = self.spawn(self._resume(), "Could not sign in")

    def _client(self, session: str | None = None):
        from .carrier.telegram import TelegramCarrier
        if not (self.config["api_id"] and self.config["api_hash"]):
            raise ValueError("Add your Telegram app key first.")
        return TelegramCarrier(self.config["api_id"], self.config["api_hash"], session,
                               lambda s: self.log(f"Telegram asked to slow down. Continuing in {s} s."))

    async def _resume(self) -> None:
        self.status = "connecting"
        self.emit()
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
        if not self.demo:
            hold = await self.carrier.open_hold(self.config["hold"])
            self.config.update(hold=hold)
        self.cargo = Cargo(self.carrier, self.cache, self._master)
        self._set_limits()
        self._check_lock()
        try:
            await self.pull()
        except (OSError, ValueError) as e:
            self.sync_error = str(e)
            self.fail("Could not read the saved file list", e)
        self.status = "ready"
        self.log(f"Signed in as {self.user['name']}.")
        now = time.monotonic()
        self._due = {"pull": now + PULL_EVERY, "tend": now + 10, "check": now + 300, "sweep": now + 60, "push": now + 2,
                     "scrub": now + 600}
        self._chores = asyncio.create_task(self._run_chores())
        if self.config["auto_mount"] and not self.demo and self.drive.ready():
            self.spawn(self.drive.mount(), "Could not mount the drive")

    async def sign_out(self) -> None:
        if self.status == "ready" and self.manifest.local("dirty") and not self.locked:
            await self.exchange()  # raises if the file list cannot be saved, before anything is erased
        await self._stop_work(close=False)
        if self.carrier and not self.demo:
            await self.carrier.sign_out()
        self.carrier = None
        self.manifest.wipe()
        self.cache.clear()
        self.config.update(session=None, account=None, hold=None, master_key=None, seal_uploads=False)
        self.status, self.user, self.locked, self._foreign_vault = "signed-out", None, False, None
        self.log("Signed out. Your files stay on Telegram.")

    async def _stop_work(self, close: bool = True, force: bool = False) -> None:
        await self.drive.unmount(force)  # may refuse, so it goes first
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
        await self.drive.unmount(force=True)  # queued copies stay in the write cache and resume next time
        if self.status == "ready" and self.manifest.local("dirty") and not self.locked:
            try:
                async with asyncio.timeout(30):
                    await self.exchange()
            except Exception as e:  # noqa: BLE001 - it is saved locally and goes out next time
                self.fail("The file list will be saved to Telegram next time", e)
        await self.cancel_login()
        await self._stop_work(force=True)
        for j in list(self._jobs):
            j.cancel()
        if self.cargo:
            self.cargo.close()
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
        self.config.update(master_key=master.hex(), seal_uploads=True)
        self._foreign_vault = None
        self.locked = False
        self.log("Vault unlocked on this computer.")
        self.spawn(self.exchange(), "Sync failed")

    async def vault_change(self, old: str, new: str) -> None:
        if not (vault := self._vault()) or self.locked:
            raise ValueError("Unlock the vault first.")
        master = await asyncio.to_thread(sealing.unwrap, vault, old)
        self.manifest.share("vault", await asyncio.to_thread(sealing.wrap, master, new))
        self.log("Vault passphrase changed.")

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

    def _unpack(self, raw: bytes) -> dict | None:
        """None when it is sealed and we cannot open it."""
        if not raw.startswith(MAGIC):
            raise ValueError("The saved file list is not in a format this version understands.")
        head, _, body = raw[len(MAGIC):].partition(b"\n")
        info = json.loads(head)
        if info["sealed"]:
            master = self._master()
            if master is None or sealing.key_id(master) != info["vault"]["id"]:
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
                self.revision += 1
                self.log("Changes from another computer arrived.")
        self._check_lock()
        self.sync_error = ""
        self.manifest.set_local("synced_at", time.time())
        if behind:
            self._changed()
        self.emit()
        return behind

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
                "scrub": (self.scrub, SCRUB_EVERY, "Could not check stored files")}
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            for name, (fn, every, what) in plan.items():
                if self._due.get(name, float("inf")) > now or (self.locked and name != "pull"):
                    continue
                self._due[name] = now + every if every else float("inf")
                try:
                    async with self._chores_lock:
                        await fn()
                    self.offline = False
                except SignedOut as e:
                    self.spawn(self._dropped(str(e)), "Sign-out failed")
                    return
                except Exception as e:  # noqa: BLE001
                    self.fail(what, e)
                    self._due[name] = time.monotonic() + max(every, 60)
            if self.config["import_auto"] and not self.locked and self.harbor.sources() and time.time() >= self.next_import():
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
        self.discard(self.manifest.expire(time.time() - self.config["trash_days"] * 86400))
        queue, now = self.manifest.local("discard", []), time.time()
        used = self.manifest.live_refs()
        ready = [q for q in queue if q[2] <= now]
        groups: dict[str, list[int]] = {}
        for c, m, _ in ready:
            if (c, m) not in used:
                groups.setdefault(c, []).append(m)
        failed = set()
        for chat, ids in groups.items():
            try:
                await self.carrier.delete(chat, ids)
            except Exception as e:  # noqa: BLE001
                failed.add(chat)
                self.fail("Could not delete old messages, will retry", e)
        done = [q for q in ready if q[0] not in failed]
        self.manifest.set_local("discard", [q for q in self.manifest.local("discard", []) if q not in done])

    async def empty_trash(self, node_id: str | None = None) -> None:
        self.discard(self.manifest.empty_trash(node_id))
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

    async def receive(self, path: str, source: AsyncIterator[bytes], total: int | None, mtime: float | None = None):
        """Store a file at `path`. It appears on the drive only once Telegram has all of it."""
        self._check_writable()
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
        for old in [k for k, v in self.transfers.items() if v.path == path and v.state == "failed"]:
            del self.transfers[old]
        head = bytearray()
        t = Transfer(path, "up", total)
        self.transfers[t.id] = t

        def progress(n: int) -> None:
            t.done = n
            self.emit()

        async def work() -> list[dict]:
            chat = await self.harbor.chat_for(path)
            return await self.cargo.stow(sampled(source, head), total, path, chat, self.config["seal_uploads"], progress)

        t.task = asyncio.create_task(work())
        self.emit()
        try:
            parts = await t.task
        except asyncio.CancelledError:
            self.transfers.pop(t.id, None)
            self.emit()
            if t.task.cancelled() and t.state == "cancelled":
                self._refused[path] = time.time() + 20  # the mount retries once; refuse that retry
                self.log(f"Cancelled {path}.")
                raise Cancelled("This upload was cancelled.") from None
            t.task.cancel()
            raise
        except Exception as e:
            t.state, t.error = "failed", str(e) or type(e).__name__
            self.fail(f"Upload failed for {path}", e)
            raise
        del self.transfers[t.id]
        size = sum(p["n"] for p in parts)
        try:
            node = self.manifest.put(path, size, parts, mtime)
        except Exception:
            self.discard(parts)
            raise
        self._inspect(node, path, bytes(head), replaced=there is not None and node.id == there.id)
        secs = max(time.time() - t.started, 0.01)
        self.log(f"Stored {path} ({size / 1048576:.1f} MB, {size / 1048576 / secs:.1f} MB/s).")
        return node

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
        if ok is not None:
            seen = self.manifest.local("checked", {})
            seen[f"{part['c']}:{part['m']}"] = time.time()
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
        if not daily or self._needs_attention():
            return
        users: dict[tuple, list] = {}
        parts: dict[tuple, dict] = {}
        for n in self.manifest.files():
            for p in n.parts:
                if "h" in p or "s" in p:
                    users.setdefault(ref(p), []).append(n)
                    parts[ref(p)] = p
        seen = self.manifest.local("checked", {})
        names = {r: f"{r[0]}:{r[1]}" for r in parts}
        seen = {k: v for k, v in seen.items() if k in set(names.values())}
        self.manifest.set_local("checked", seen)
        for r in sorted(parts, key=lambda r: (seen.get(names[r], 0), r)):
            if parts[r]["n"] > left or seen.get(names[r], 0) > now - 86400:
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
        elif t.task:
            t.state = "cancelled"
            t.task.cancel()
            self.spawn(self.drive.forget(t.path), "Could not drop the queued copy")
        self.emit()

    async def read(self, node, start: int, end: int) -> AsyncIterator[bytes]:
        self._need_ready()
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
            "folder_channels": bool, "auto_mount": bool, "import_auto": bool, "start_hidden": bool, "privacy": bool,
            "read_only": bool, "up_limit_kb": lambda v: min(1 << 20, max(0, int(v))),
            "down_limit_kb": lambda v: min(1 << 20, max(0, int(v))), "scrub_mb_day": lambda v: min(102400, max(0, int(v))),
            "label": lambda v: safe_name(str(v), "Personal Storage")[:32],
            "letter": lambda v: _one_of(str(v).upper()[:1], "DEFGHIJKLMNOPQRSTUVWXYZ"),
            "write_mode": lambda v: _one_of(v, ("direct", "cache")),
            "import_mode": lambda v: _one_of(v, ("interval", "daily")),
            "write_cache_gb": lambda v: min(500, max(1, int(v))), "read_cache_mb": lambda v: min(102400, max(0, int(v))),
            "trash_days": lambda v: min(365, max(0, int(v))), "import_minutes": lambda v: min(1440, max(5, int(v))),
            "import_time": lambda v: datetime.strptime(v, "%H:%M").strftime("%H:%M"),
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
            self.cache.clear()
            self.cache = BlockCache(self.config.cache_root / "blocks", self.config["read_cache_mb"] << 20)
            if self.cargo:
                self.cargo.cache = self.cache
        if "read_cache_mb" in clean:
            self.cache.limit = clean["read_cache_mb"] << 20
            self.cache.shrink()
        self._set_limits()
        if remount:
            self.spawn(self.drive.mount(), "Could not mount the drive")
        self.emit()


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
