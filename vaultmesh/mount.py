"""The drive itself: a file system that keeps nothing on this computer.

Files are written straight through to the carrier. WinFsp (or FUSE) calls the methods of `Files` on its own threads;
everything that touches the engine is handed to the engine's loop.

Windows sends several blocks of a file at once and in any order, while holding a lock on the file. So a block that
comes early is kept in memory and its caller is released at once: making it wait would block the one it waits for.
"""

import asyncio
import errno
import itertools
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from ctypes.util import find_library
from pathlib import Path

from .cargo import Locked
from .carrier import Gone
from .manifest import ROOT, Exists, ManifestError, NoParent, NotFound, WrongKind, fold
from .outbox import Left

CAPACITY = 1 << 50       # what Explorer shows as the size of the drive
IN_MEMORY = 64 << 20     # files up to this size can be edited in place; larger ones can only be written front to back
AHEAD = 4 << 20          # copies larger than this are sent while they arrive, so the program does not wait at the end
EARLY = 64 << 20         # the most that may arrive ahead of a missing block
PREFETCH = 8 << 20
OPENED = 4 << 20          # reading this much counts as opening a file
WRITES = os.O_WRONLY | os.O_RDWR
WINDOWS = os.name == "nt"
ASIDE = "/.fuse_hidden"    # libfuse renames a deleted file to this while a program still has it open


def fail(code: int) -> OSError:
    return OSError(code, os.strerror(code))


def errno_of(e: BaseException) -> int:
    for kinds, code in (((NotFound, NoParent), errno.ENOENT), (Exists, errno.EEXIST), (WrongKind, errno.EISDIR),
                        ((ManifestError, Locked, ValueError), errno.EACCES), (Gone, errno.EIO)):
        if isinstance(e, kinds):
            return code
    return getattr(e, "errno", None) or errno.EIO


class Draft:
    """A file while it is being written. Small ones live in memory until they are closed; large ones are on their
    way to the carrier from the first block."""

    def __init__(self, files: "Files", path: str, node, new: bool):
        self.files, self.path, self.node = files, path, node
        self.lock = threading.RLock()
        self.users = 0
        self.dirty = new
        self.loaded = new or node is None or node.size == 0
        self.size = 0 if new or node is None else node.size
        self.mtime: float | None = None
        self.gone = False
        self.lost = False             # an error was already reported to the program
        self.buf = bytearray()        # everything up to `front`, unless streaming
        self.front = 0                # bytes received without a gap
        self.early: dict[int, bytes] = {}
        self.declared = 0             # size announced before the first byte, as Explorer does
        self.queue: asyncio.Queue | None = None
        self.upload = None            # the running upload, once streaming
        self.streamed = False         # the bytes were passed on and are no longer here
        self.saving = False
        self.ahead = False            # sent while it arrives, but also still in memory
        self.posted = None            # waiting in the outbox; it is safe there, and still readable here
        self.prior = None             # an older version in there, until this one is saved
        self.changed_back = False     # something already sent was changed, so all of it is sent at the end

    @property
    def in_transit(self) -> bool:
        return self.saving or self.ahead or (self.streamed and self.dirty and not self.lost)

    # -------------------------------------------------------- called by the file system

    def write(self, data: bytes, at: int) -> int:
        with self.lock:
            self._reopen()
            if self.gone or self.lost:
                raise fail(errno.EIO)
            self._load()
            if self.streamed and (at < self.front or not self.dirty):
                self.files.say(f"{self.path} is too large to change in place. Copy it to your computer, change it and copy it back.")
                raise fail(errno.EACCES)
            self.dirty = True
            if at < self.front:
                self._recall()
            self.size = max(self.size, at + len(data))
            try:
                if at > self.front:
                    self.early[at] = data
                    if sum(map(len, self.early.values())) > EARLY:
                        raise fail(errno.EFBIG)
                    return len(data)
                self._advance(at, data)
                if self.declared and self.front == self.size == self.declared:
                    self.declared = 0
                    self.save()  # before the program hears that its last block is written: a move deletes the original next
            except BaseException:
                self.lost = True
                self.abandon()
                raise
            return len(data)

    def _advance(self, at: int, data: bytes) -> None:
        if not self.streamed and max(self.declared, self.front, at + len(data)) > IN_MEMORY:
            self._start_stream()
        while True:
            if self.streamed:
                if new := data[self.front - at:]:
                    self.front += len(new)
                    self.files.wait(self._feed(new))
            else:
                had = self.front
                self.buf[at:at + len(data)] = data
                self.front = len(self.buf)
                if self.ahead:
                    self.files.wait(self._feed(bytes(self.buf[had:])))
                elif self.declared > AHEAD and not self.changed_back and self.size == self.declared:
                    self.ahead = True
                    self._send(self.declared)
            at = min(self.early, default=self.front + 1)
            if at > self.front:
                return
            data = self.early.pop(at)

    def _start_stream(self) -> None:
        self.streamed = True
        self._send(self.declared or None)
        self.buf = bytearray()

    def _send(self, total: int | None) -> None:
        self._overtake()
        # Editable copies already have a complete buffer. Keep at most two more writes queued behind the sender.
        self.queue = asyncio.Queue(2 if self.ahead else 8)
        self.upload = self.files.start(self.files.e.receive(self.path, self._source(), total, self.mtime))
        for i in range(0, len(self.buf), 1 << 20):
            self.files.wait(self._feed(bytes(self.buf[i:i + (1 << 20)])))

    def _recall(self) -> None:
        """What was sent ahead is no longer right. The blocks that still are will be found when all of it is sent."""
        if self.ahead:
            self.changed_back, self.ahead = True, False
            self.abandon()
            self.upload = None

    async def _source(self):
        while (chunk := await self.queue.get()) is not None:
            yield chunk

    async def _feed(self, chunk: bytes | None) -> None:
        """Waits while the carrier is slower than the program."""
        upload = asyncio.wrap_future(self.upload)
        upload.add_done_callback(lambda f: f.cancelled() or f.exception())  # reported by whoever waits for the upload
        putting = asyncio.ensure_future(self.queue.put(chunk))
        await asyncio.wait({putting, upload}, return_when=asyncio.FIRST_COMPLETED)
        if not putting.done():
            putting.cancel()
            await upload
            raise OSError("The upload ended early.")

    def _load(self) -> None:
        """Bring a stored file into memory before its first change."""
        if self.loaded:
            return
        if self.node.size > IN_MEMORY:
            self.files.say(f"{self.path} is too large to change in place. Copy it to your computer, change it and copy it back.")
            raise fail(errno.EACCES)
        self.buf = bytearray(self.files.wait(self.files.fetch(self.node, 0, self.node.size)))
        self.front, self.loaded = len(self.buf), True

    def truncate(self, size: int) -> None:
        with self.lock:
            if size == self.size:
                return
            self._reopen()
            if self.streamed:
                raise fail(errno.EACCES)
            if size == 0:
                self.loaded = True
            self._load()
            self._recall()
            self.dirty = True
            if size < self.front:
                del self.buf[size:]
                self.front = size
            self.early = {k: v[:size - k] for k, v in self.early.items() if k < size}
            self.size = size
            self.declared = size if self.front == 0 and not self.early else 0

    def read(self, size: int, at: int) -> bytes:
        with self.lock:
            if self.streamed:
                if self.dirty or self.node is None:
                    raise fail(errno.EACCES)
                return self.files.wait(self.files.fetch(self.node, at, min(at + size, self.size)))
            if not self.loaded:
                return self.files.wait(self.files.fetch(self.node, at, min(at + size, self.size)))
            return bytes(self._whole()[at:at + size])

    def _whole(self) -> bytearray:
        if self.front == self.size:
            return self.buf
        if self.size > IN_MEMORY:
            raise fail(errno.EFBIG)
        out = self.buf + bytes(self.size - self.front)  # gaps read as zeros, as on any disk
        for at, data in self.early.items():
            out[at:at + len(data)] = data
        return out

    def save(self) -> None:
        """Returns once the file is safe: with the carrier, or for a small one in the outbox."""
        with self.lock:
            if self.gone or not self.dirty or self.posted:
                return
            if self.streamed:
                if self.front != self.size:
                    raise OSError("The copy stopped before the end of the file.")
                self.files.wait(self._feed(None))
                self.node = self.upload.result()
            elif self.ahead and self.front == self.size:
                self.saving = True
                try:
                    self.files.wait(self._feed(None))
                    self.node = self.upload.result()
                finally:
                    self.saving = self.ahead = False
            else:
                self._recall()
                data = bytes(self._whole())
                if self.files.e.outbox.fits(len(data)):
                    return self._post(data)

                self._overtake()

                async def once():
                    for i in range(0, len(data), 1 << 20):
                        yield data[i:i + (1 << 20)]
                self.upload = self.files.start(self.files.e.receive(self.path, once(), len(data), self.mtime))
                self.saving = True
                try:
                    self.node = self.upload.result()
                finally:
                    self.saving = False
            self.dirty = False
            self._overtaken()
            if self.mtime and abs(self.node.mtime - self.mtime) > 0.001:  # the date came after the upload had begun
                self.node = self.files.call(self.files.m.touch, self.path, self.mtime)

    def _post(self, data: bytes) -> None:
        out = self.files.e.outbox
        item = self.files.wait(out.accept(self.path, data, self.mtime, self.prior))
        self.posted, self.prior = item, None
        self.files.loop.call_soon_threadsafe(item.done.add_done_callback, lambda _: self.files.settle(self, item))

    def _reopen(self) -> None:
        """It changes again. What was posted stays on its way until the next version takes its place."""
        if self.posted:
            self.prior, self.posted = self.posted, None

    def _overtake(self) -> None:
        """This version does not go through the outbox, so an older one in there must not arrive after it."""
        if self.prior:
            self.files.wait(self.files.e.outbox.withdraw(self.prior, keep=True))

    def _overtaken(self) -> None:
        if self.prior:
            self.prior.spot.unlink(missing_ok=True)
            self.prior = None

    def abandon(self) -> None:
        if self.upload:
            self.upload.cancel()

    def set_time(self, mtime: float) -> None:
        self.mtime = mtime
        if self.node and not self.dirty:
            self.files.call(self.files.m.touch, self.path, mtime)


class CopiesOut:
    """Which files are being copied off the drive right now.

    WinFsp keeps a file locked while any read of it is unanswered. A copy always has several under way, so the file is
    never free, and another opener would retry without a pause until the copy ends, freezing Explorer. Such an opener
    is refused instead. Programs that play or show a file read one block at a time and leave gaps, so they share it."""

    LINGER = 0.3

    def __init__(self):
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def begin(self, key: str) -> None:
        with self._lock:
            self._running[key] = n = self._running.get(key, 0) + 1
            if n > 1:
                self._until[key] = float("inf")

    def end(self, key: str) -> None:
        with self._lock:
            self._running[key] -= 1
            if self._running[key] < 2 and key in self._until:
                self._until[key] = time.monotonic() + self.LINGER
            if not self._running[key]:
                del self._running[key]

    def __contains__(self, key: str) -> bool:
        with self._lock:
            if self._until.get(key, 0) > time.monotonic():
                return True
            self._until.pop(key, None)
            return False


class Files:
    """What WinFsp and FUSE call. Paths always start with a slash."""

    use_ns = True

    def __init__(self, engine, loop: asyncio.AbstractEventLoop):
        self.e, self.m, self.loop = engine, engine.manifest, loop
        self.drafts: dict[str, Draft] = {}
        self.open_files: dict[int, tuple] = {}   # number -> (draft or None, node or None)
        self.reading: dict[int, int] = {}        # number -> where the last read ended
        self.amount: dict[int, int] = {}         # number -> bytes read
        self.copies_out = CopiesOut()
        self.aside: dict[str, object] = {}       # deleted files that are still open, by the name libfuse gave them
        self._numbers = itertools.count(1)
        self._seen: tuple[int, dict] = (-1, {})  # version of the list, and what Windows asks about all the time
        self._lock = threading.RLock()
        self._warm: set[asyncio.Task] = set()
        self.session = None

    # -------------------------------------------------------- crossing into the engine's loop

    def start(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def wait(self, coro):
        return self.start(coro).result()

    def call(self, fn, *args):
        async def run():
            return fn(*args)
        return self.wait(run())

    def say(self, text: str) -> None:
        self.loop.call_soon_threadsafe(self.e.log, text, True)

    async def fetch(self, node, start: int, end: int) -> bytes:
        return b"".join([c async for c in self.e.read(node, start, end)]) if end > start else b""

    def __getattribute__(self, name):
        """Every operation reports engine errors as error numbers."""
        fn = object.__getattribute__(self, name)
        if name not in OPERATIONS:
            return fn

        def guarded(*args):
            try:
                return fn(*args)
            except Exception as e:  # noqa: BLE001 - nothing may escape into the driver
                raise fail(errno_of(e)) from e
            except asyncio.CancelledError:
                raise fail(errno.EIO) from None
        return guarded

    # -------------------------------------------------------- the drive as a whole

    def init_with_config(self, conn, config) -> None:
        import mfusepy
        self.session = mfusepy._libfuse.fuse_get_context().contents.fuse
        if conn is not None and WINDOWS:
            conn.enable_capability(mfusepy.FuseCapability.CASE_INSENSITIVE)

    def statfs(self, path):
        unit = 1 << 16
        used = self.call(self.m.stats)["bytes"]
        free = (CAPACITY - used) // unit
        return {"f_bsize": unit, "f_frsize": unit, "f_blocks": CAPACITY // unit, "f_bfree": free, "f_bavail": free,
                "f_namemax": 255}

    def settle(self, draft: Draft, item) -> None:
        """The outbox is done with a file. Called on the loop, but the draft's lock may be held by someone waiting for the loop."""
        def work():
            with draft.lock:
                if draft.posted is not item:  # changed, renamed or deleted since
                    return
                why = asyncio.CancelledError() if item.done.cancelled() else item.done.exception()
                try:
                    if why is None:
                        draft.node = item.done.result()
                        if draft.mtime and abs(draft.node.mtime - draft.mtime) > 0.001:  # the date came after the file
                            draft.node = self.call(self.m.touch, draft.path, draft.mtime)
                        draft.dirty = False
                    else:
                        draft.lost = True
                        if not isinstance(why, Left) and not draft.gone:
                            self._keep(draft, why)
                            item.spot.unlink(missing_ok=True)
                finally:
                    draft.posted = None
            with self._lock:
                if self.drafts.get(fold(draft.path)) is draft and not draft.users:
                    del self.drafts[fold(draft.path)]
        threading.Thread(target=work, name="settle", daemon=True).start()

    def unsaved(self) -> list[Draft]:
        return [d for d in list(self.drafts.values()) if d.dirty and not d.lost and not d.gone]

    # -------------------------------------------------------- looking

    def _attributes(self, is_dir: bool, size: int, mtime: float) -> dict:
        rights = 0o777 if WINDOWS else 0o755 if is_dir else 0o644
        if self.e.config["read_only"]:
            rights &= 0o555
        t = int(mtime * 1e9)
        return {"st_mode": (stat.S_IFDIR if is_dir else stat.S_IFREG) | rights, "st_nlink": 1, "st_size": size,
                "st_mtime": t, "st_ctime": t, "st_atime": t, "st_birthtime": t, **OWNER}

    def getattr(self, path, fh=None):
        if self.e.locked and path != "/" and fold(path) not in self.drafts:  # a locked vault does not show names either
            raise fail(errno.ENOENT)
        if (d := self.drafts.get(fold(path))) and not d.gone and (d.dirty or d.node):
            return self._attributes(False, d.size, d.mtime or (d.node.mtime if d.node else time.time()))
        if n := self.aside.get(path):
            return self._attributes(n.is_dir, n.size, n.mtime)
        if (known := self._details(path)) is None:
            raise fail(errno.ENOENT)
        return self._attributes(*known)

    def _details(self, path: str) -> tuple | None:
        (version, seen), key = self._seen, fold(path)
        if version == self.m.version and key in seen:
            return seen[key]

        def look():
            n = self.m.find(path)
            self._remember({key: n and (n.is_dir, n.size, n.mtime)})
            return n and (n.is_dir, n.size, n.mtime)
        return self.call(look)

    def _remember(self, found: dict) -> None:
        """Only on the engine's loop, where the list cannot change in between."""
        version, seen = self._seen
        if version != self.m.version or len(seen) > 50_000:
            self._seen = self.m.version, found  # one assignment: a reader gets the old pair or the new one
        else:
            seen.update(found)

    def readdir(self, path, fh):
        if self.e.locked:
            return [".", ".."]
        def look():
            under = fold(path.rstrip("/")) + "/"
            names, details = {}, {}
            for name, key, kind, size, mtime in self.m.details(self.m.need(path).id):
                names[key] = name
                details[under + key] = (kind == "d", size, mtime)
            self._remember(details)
            return names
        names = self.call(look)
        for d in list(self.drafts.values()):
            head, _, name = d.path.rpartition("/")
            if fold(head or "/") == fold(path) and d.dirty and not d.gone:
                names.setdefault(fold(name), name)
        return [".", "..", *names.values()]

    # -------------------------------------------------------- folders and names

    def mkdir(self, path, mode):
        self.call(self._changing, self.m.mkdir, path)

    def _changing(self, fn, *args):
        self.e._check_writable()
        return fn(*args)

    def rmdir(self, path):
        if len(self.readdir(path, 0)) > 2:
            raise fail(errno.ENOTEMPTY)
        self.call(self._changing, self.m.remove, path)

    def unlink(self, path):
        if self.aside.pop(path, None):
            return
        with self._lock:
            d = self.drafts.pop(fold(path), None)
        if d:
            d.gone = True
            d.abandon()
            for item in filter(None, (d.posted, d.prior)):
                self.wait(self.e.outbox.withdraw(item))
            if self.call(self.m.find, path) is None:
                return
        self.call(self._changing, self.m.remove, path)

    def rename(self, old, new):
        under = fold(old) + "/"
        for key, d in list(self.drafts.items()):
            if key == fold(old) or key.startswith(under):
                if d.streamed and d.dirty:
                    raise fail(errno.EBUSY)
                d.save()
        if ASIDE in new and ASIDE not in old:
            node = self.call(self.m.find, old)
            self.unlink(old)  # into the trash under its own name
            self.aside[new] = node
            return
        again = []  # not stored yet: they go out under the new name instead
        for key, d in list(self.drafts.items()):
            if (key == fold(old) or key.startswith(under)) and d.posted:
                with d.lock:
                    if (item := d.posted) is None:
                        continue
                    self.call(self._changing, self.m._place, new)
                    d.posted = None
                    if node := self.wait(self.e.outbox.withdraw(item, keep=True)):
                        d.node, d.dirty = node, False
                        item.spot.unlink(missing_ok=True)
                    else:
                        d.prior = item
                        again.append(d)
        if (there := self.drafts.get(fold(new))) and fold(new) != fold(old):  # what it replaces may be on its way as well
            there.gone = True
            for item in filter(None, (there.posted, there.prior)):
                self.wait(self.e.outbox.withdraw(item))
        with self._lock:
            try:
                if not again or self.call(self.m.find, old):
                    self.call(self._changing, self.e.move, old, new)
                for key, d in list(self.drafts.items()):
                    if key == fold(old) or key.startswith(under):
                        del self.drafts[key]
                        d.path = new + d.path[len(old):]
                        self.drafts[fold(d.path)] = d
            finally:
                for d in again:
                    d.save()

    def utimens(self, path, times=None):
        mtime = times[1] / 1e9 if times else time.time()
        if d := self.drafts.get(fold(path)):
            return d.set_time(mtime)
        n = self.call(self.m.find, path)
        if n and n.id != ROOT and abs(n.mtime - mtime) > 0.001:
            self.call(self._changing, self.m.touch, path, mtime)

    def chmod(self, path, mode):
        pass

    def chown(self, path, uid, gid):
        pass

    # -------------------------------------------------------- files

    def _number(self, draft, node) -> int:
        n = next(self._numbers)
        self.open_files[n] = (draft, node)
        return n

    def _draft(self, path: str, new: bool) -> Draft:
        """The file being written at `path`. A draft leaves the table only after it is stored, so when there is none
        the stored version, looked up under the same lock, is the latest."""
        with self._lock:
            d = self.drafts.get(fold(path))
            if d is None or d.lost:
                node = None if new else self.call(self.m.find, path)
                if node is None and not new:
                    raise fail(errno.ENOENT)
                d = self.drafts[fold(path)] = Draft(self, path, node, new)
            d.users += 1
            return d

    def create(self, path, mode, fi=None):
        self.call(self._changing, self.m._place, path)
        self.call(self.e.keys.sealing_for, path)  # a locked folder says so now, not after the copy
        return self._number(self._draft(path, True), None)

    def open(self, path, flags):
        if WINDOWS and fold(path) in self.copies_out:
            raise fail(errno.EACCES)
        if flags & WRITES:
            self.call(self._changing, lambda: None)
            self.call(self.e.keys.sealing_for, path)
        with self._lock:
            d = self.drafts.get(fold(path))
            if WINDOWS and d and d.in_transit and d.users:
                # Never let this through: WinFsp locks the file while a block uploads and retries other openers without
                # a pause, which freezes Explorer and burns a processor core for as long as the copy runs.
                raise fail(errno.EACCES)
            if not flags & WRITES and (d is None or d.lost):
                if (node := self.call(self.m.find, path)) is None:
                    raise fail(errno.ENOENT)
                return self._number(None, node)
            d = self._draft(path, False)
        if flags & os.O_TRUNC:
            d.truncate(0)
        return self._number(d, None)

    def truncate(self, path, length, fh=None):
        if fh in self.open_files and self.open_files[fh][0]:
            return self.open_files[fh][0].truncate(length)
        number = self.open(path, os.O_RDWR)
        try:
            self.open_files[number][0].truncate(length)
        finally:
            self.release(path, number)

    def write(self, path, data, offset, fh):
        return self.open_files[fh][0].write(data, offset)

    def read(self, path, size, offset, fh):
        self.copies_out.begin(fold(path))
        try:
            return self._read(size, offset, fh)
        finally:
            self.copies_out.end(fold(path))

    def _read(self, size, offset, fh):
        draft, node = self.open_files[fh]
        if draft:
            if draft.dirty or draft.node is None or draft.loaded and not draft.streamed:
                return draft.read(size, offset)
            node = draft.node
        end = min(offset + size, node.size)
        near = abs(offset - self.reading.get(fh, 0)) <= PREFETCH
        self.reading[fh] = max(end, 0)
        self.amount[fh] = self.amount.get(fh, 0) + max(end - offset, 0)

        async def get():
            if near and offset:
                self.e.cargo.warm(node.parts, end, min(end + PREFETCH, node.size))
            return await self.fetch(node, offset, end)
        return self.wait(get())

    def flush(self, path, fh):
        """Outside Windows a program hears about problems only here, when it closes the file, and `mv` deletes the
        original right after. An empty file waits for `release`: a shell closes its copy before anything is written."""
        draft, _ = self.open_files[fh]
        if WINDOWS or draft is None or draft.lost or draft.gone or not draft.size or draft.front != draft.size:
            return  # with a gap, blocks are still on their way, as happens on macOS
        try:
            draft.save()
        except BaseException:
            draft.lost = True
            draft.abandon()
            raise

    def fsync(self, path, datasync, fh):
        pass

    def release(self, path, fh):
        draft, node = self.open_files.pop(fh)
        self.reading.pop(fh, None)
        got = self.amount.pop(fh, 0)
        if node and got >= min(node.size, OPENED) > 0:  # more than Explorer reads for an icon
            self.loop.call_soon_threadsafe(self.m.opened, node.id)
        if draft is None:
            return
        with draft.lock:
            draft.users -= 1
            if draft.users:
                return
            try:
                if draft.lost or draft.gone:
                    draft.abandon()
                else:
                    draft.save()
            except BaseException as e:  # noqa: BLE001 - the program has already moved on; keep its data
                draft.lost = True
                draft.abandon()
                if not draft.gone:  # deleted while it was being stored: nobody wants it
                    self._keep(draft, e)
        with self._lock:
            if self.drafts.get(fold(draft.path)) is draft and not draft.users and not draft.posted:
                del self.drafts[fold(draft.path)]

    def _keep(self, draft: Draft, why: BaseException) -> None:
        """The program believes its file is saved, but the carrier did not take it."""
        text = f"{draft.path} was not saved to the drive ({why or type(why).__name__})."
        if not draft.streamed and draft.size:
            folder: Path = self.e.config.root / "unsent"
            folder.mkdir(exist_ok=True)
            spot = folder / f"{int(time.time())} {draft.path.rsplit('/', 1)[-1]}"
            spot.write_bytes(draft._whole())
            text += f" A copy is in {spot}."
        self.loop.call_soon_threadsafe(self.e.alert, "unsent", draft.path, text)


OPERATIONS = {"statfs", "getattr", "readdir", "mkdir", "rmdir", "unlink", "rename", "utimens", "create", "open", "truncate",
              "write", "read", "flush", "release"}
OWNER = {} if WINDOWS else {"st_uid": os.getuid(), "st_gid": os.getgid()}


def _choose_library() -> None:
    """FUSE 2 sends blocks of 4 KB, FUSE 3 of up to 1 MB. On macOS, FUSE-T is used when macFUSE is missing."""
    lib = Path("/usr/local/lib")
    if sys.platform == "darwin" and not (lib / "libfuse.2.dylib").exists() and (lib / "libfuse-t.dylib").exists():
        os.environ.setdefault("FUSE_LIBRARY_PATH", str(lib / "libfuse-t.dylib"))
    if sys.platform.startswith("linux") and "FUSE_LIBRARY_NAME" not in os.environ and find_library("fuse3"):
        os.environ["FUSE_LIBRARY_NAME"] = "fuse3"


def detach(target: str) -> None:
    """Take a folder off the file system even when a program still uses it. Blocking: never call it from the engine's loop."""
    if sys.platform == "darwin":
        tries = [["umount", target], ["umount", "-f", target], ["diskutil", "unmount", "force", target]]
    else:
        tool = shutil.which("fusermount3") or shutil.which("fusermount") or "fusermount3"
        tries = [[tool, "-u", target], [tool, "-uz", target]]
    for command in tries:
        try:
            if subprocess.run(command, capture_output=True, timeout=4).returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass


PATHS = {"statfs", "getattr", "readdir", "mkdir", "rmdir", "unlink", "utimens", "create", "open", "truncate", "write", "read", "flush",
         "release", "chmod", "chown", "fsync"}


class Window:
    """One folder of the drive, looking like a whole drive. `root` follows the folder when it is moved or renamed."""

    use_ns = True

    def __init__(self, files: Files, root: str):
        self.files, self.root = files, root

    def _in(self, path: str) -> str:
        return self.root + path if path != "/" else self.root

    def __getattr__(self, name):
        fn = getattr(self.files, name)
        if name == "rename":
            return lambda old, new: fn(self._in(old), self._in(new))
        return (lambda path, *args: fn(self._in(path), *args)) if name in PATHS else fn


class Mount:
    """Runs the file system on a thread of its own."""

    def __init__(self, engine, target: str, root: str = "", label: str = ""):
        self.files, self.target = Files(engine, asyncio.get_running_loop()), target
        self.window = Window(self.files, root) if root else None
        self.error = ""
        self._label = (label or engine.config["label"]).replace(",", " ")
        self.thread = threading.Thread(target=self._run, name="drive", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        try:
            _choose_library()
            import mfusepy
            options = {"fsname": "vaultmesh"}
            if WINDOWS:
                options = {"volname": self._label, "FileSystemName": "VaultMesh", "uid": -1, "gid": -1}
            elif sys.platform == "darwin":
                options = {"volname": self._label}
            mfusepy.FUSE(self.window or self.files, self.target, foreground=True, **options)
        except Exception as e:  # noqa: BLE001
            self.error = str(e) or type(e).__name__

    @property
    def alive(self) -> bool:
        return self.thread.is_alive()

    async def stop(self) -> None:
        for d in self.files.unsaved():
            d.abandon()
        if self.alive and self.files.session:
            import ctypes

            import mfusepy
            if sys.platform == "darwin":  # umount there may ask the drive something, so the drive must still answer
                await asyncio.to_thread(detach, self.target)
                await asyncio.to_thread(self.thread.join, 2)
                if not self.alive:
                    return
            await asyncio.to_thread(mfusepy._libfuse.fuse_exit, ctypes.c_void_p(self.files.session))
            if not WINDOWS:  # the request loop notices only when something wakes it
                await asyncio.to_thread(detach, self.target)
        # Elsewhere the folder is gone by now, and a thread that has not noticed must not hold up quitting.
        await asyncio.to_thread(self.thread.join, 15 if WINDOWS else 5)
