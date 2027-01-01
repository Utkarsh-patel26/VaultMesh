"""Small files on their way from the drive to the carrier.

A program that saves a small file goes on as soon as the file lies here, encrypted and flushed to the disk, instead of after a round trip
to Telegram. Files that arrive together leave together, in shared messages. Nothing stays: a file goes when the carrier has it. After a
crash the next start sends what is left. Large files never come here, they are sent while they arrive."""

import asyncio
import json
import os
import time
import uuid
from contextlib import suppress
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import chunks
from .cargo import Locked
from .carrier import SignedOut
from .manifest import ManifestError, split

LARGEST = 4 << 20        # above this a file is sent while it arrives
ROOM = 64 << 20          # the most that waits here; then programs wait as well
GATHER = 0.15            # seconds in which files count as arriving together
AT_ONCE = 4
AGAIN = (1, 4, 15, 60) + (300,) * 12  # seconds before further tries. A moved file has no original any more, so give up late


class Left(Exception):
    """The app stopped first. The file is still on this computer and goes out after the next start."""


class Item:
    def __init__(self, path: str, data: bytes, mtime: float | None, spot: Path, base: str | None):
        self.path, self.data, self.mtime, self.spot, self.base = path, data, mtime, spot, base
        self.done: asyncio.Future = asyncio.get_running_loop().create_future()
        self.done.add_done_callback(lambda f: f.cancelled() or f.exception())
        self.task: asyncio.Task | None = None
        self.again = False  # from an earlier run: no program waits for it


class Outbox:
    def __init__(self, engine):
        self.e, self.folder = engine, engine.config.root / "outbox"
        self.items: list[Item] = []
        self.bytes = 0
        self._small: list[Item] = []
        self._writing: set[str] = set()
        self._runner: asyncio.Task | None = None
        self._slots = asyncio.Semaphore(AT_ONCE)
        self._left, self._closed = self.folder.exists(), False

    def waiting(self) -> int:
        """Files here that Telegram does not have, those of an earlier run included."""
        kept = {p.name for p in self.folder.iterdir() if not p.suffix} if self.folder.exists() else set()
        return len(kept | {i.spot.name for i in self.items})

    def open(self) -> None:
        self._left, self._closed = self.folder.exists(), False

    # ------------------------------------------------------------ taking files

    def fits(self, size: int) -> bool:
        return 0 < size <= LARGEST and self.bytes + size <= ROOM

    async def accept(self, path: str, data: bytes, mtime: float | None, instead: Item | None = None) -> Item:
        """Returns once the file would survive a power failure. It replaces `instead`, if that is still on its way."""
        self.e._check_writable()
        self.e.keys.sealing_for(path)
        there = self.e.manifest.find(path)
        item = Item(path, data, mtime, self.folder / f"{time.time_ns():016x}-{uuid.uuid4().hex}", there.stamp if there else None)
        self.bytes += len(data)
        self._writing.add(item.spot.name)
        try:
            await asyncio.to_thread(self._write, item)
            if instead:
                await self.withdraw(instead)
        except BaseException:
            self.bytes -= len(data)
            item.spot.unlink(missing_ok=True)
            raise
        finally:
            self._writing.discard(item.spot.name)
        self._enter(item)
        return item

    def _enter(self, item: Item) -> None:
        if self._closed:
            self.bytes -= len(item.data)
            item.done.set_exception(Left())
            return
        self.items.append(item)
        if len(item.data) < chunks.LEAST:
            self._small.append(item)
            if self._runner is None or self._runner.done():
                self._runner = asyncio.create_task(self._run())
        else:
            item.task = asyncio.create_task(self._send(item))

    def _write(self, item: Item) -> None:
        self.folder.mkdir(exist_ok=True)
        head = json.dumps({"path": item.path, "mtime": item.mtime, "base": item.base, "at": time.time()}).encode()
        nonce = os.urandom(12)
        name = item.spot.name
        tmp = item.spot.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            f.write(nonce + AESGCM(self.e._disk_key()).encrypt(nonce, len(head).to_bytes(4, "big") + head + item.data, name.encode()))
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(item.spot)

    async def withdraw(self, item: Item, keep: bool = False):
        """A newer version, another name or a deletion takes its place. Returns what was stored if it was too late.
        With `keep` its copy stays on the disk until the caller has made the next one."""
        if item in self.items:
            self.items.remove(item)
            self.bytes -= len(item.data)
            item.done.cancel()
            if item.task:
                item.task.cancel()
                await asyncio.wait([item.task])
        if not keep:
            item.spot.unlink(missing_ok=True)
        for f in (item.task, item.done):
            if f and f.done() and not f.cancelled() and not f.exception() and f.result():
                return f.result()
        return None

    # ------------------------------------------------------------ sending

    async def _run(self) -> None:
        while self._small:
            await asyncio.sleep(GATHER)
            batch, self._small = [i for i in self._small if i in self.items], []
            with suppress(OSError, ValueError, ManifestError, Locked):  # without shared messages each goes alone, below
                async with self.e.together([(i.path, i.data, len(i.data), i.mtime) for i in batch]):
                    await self._send_all(batch)
            await self._send_all([i for i in batch if i in self.items and not i.task])

    async def _send_all(self, batch: list[Item]) -> None:
        """One try each. Further tries happen on their own, so they hold up nobody."""
        first = []
        for i in batch:
            i.task = asyncio.create_task(self._send(i))
            first.append(i.task)
        if first:
            await asyncio.wait(first)

    async def _send(self, item: Item, pause: float = 0, tries=None):
        async def once():
            yield item.data
        tries = tries or iter(AGAIN)
        await asyncio.sleep(pause)
        if item not in self.items:
            return None
        try:
            async with self._slots:
                node = await self.e.receive(item.path, once(), len(item.data), item.mtime)
        except SignedOut:
            return None
        except OSError as e:
            pause = 3 if self.e.offline else next(tries, None)
            if pause is None:
                self._finish(item, error=e)
            elif item in self.items:
                item.task = asyncio.create_task(self._send(item, pause, tries))
            return None
        except Exception as e:  # noqa: BLE001 - whoever wrote the file is told, and gets a copy
            self._finish(item, error=e)
            return None
        self._finish(item, node)
        return node

    def _finish(self, item: Item, node=None, error: BaseException | None = None) -> None:
        if item not in self.items:
            return
        self.items.remove(item)
        self.bytes -= len(item.data)
        if not item.done.done():
            item.done.set_exception(OSError(str(error) or type(error).__name__)) if error else item.done.set_result(node)
        if error and item.again:
            self.e.fail(f"{item.path} was written to the drive before the last stop and could not be sent yet. It is tried again after the next start", error)
        if not error:
            item.spot.unlink(missing_ok=True)

    # ------------------------------------------------------------ after a crash

    async def tend(self) -> None:
        """Send what the last run left behind."""
        if not self._left or self._closed or self.e.offline or self.e.locked:
            return
        found: dict[str, tuple] = {}
        for spot in sorted(self.folder.iterdir()) if self.folder.exists() else []:  # oldest first
            if spot.stem in self._writing or any(i.spot == spot for i in self.items):
                continue
            if spot.suffix == ".tmp":  # cut off while it was written; the program never heard that it was saved
                spot.unlink(missing_ok=True)
                continue
            if spot.suffix == ".damaged":
                continue
            try:
                raw = await asyncio.to_thread(spot.read_bytes)
                plain = AESGCM(self.e._disk_key()).decrypt(raw[:12], raw[12:], spot.name.encode())
            except (OSError, InvalidTag) as e:
                self.e.fail("A file that was not sent yet could not be read", e)
                spot.rename(spot.with_suffix(".damaged"))
                continue
            size = int.from_bytes(plain[:4], "big")
            head, data = json.loads(plain[4:4 + size]), plain[4 + size:]
            if older := found.pop(head["path"], None):
                older[0].unlink(missing_ok=True)  # the newer one was written before this one could be removed
            found[head["path"]] = spot, head, data
        for path, (spot, head, data) in found.items():
            there = self.e.manifest.find(path)
            if there and there.stamp != head["base"]:
                if there.size == len(data) and b"".join([c async for c in self.e.read(there, 0, there.size)]) == data:
                    spot.unlink(missing_ok=True)  # it had arrived
                    continue
                folder, _, name = ("/" + "/".join(split(path))).rpartition("/")
                path = f"{folder}/{self.e.manifest.free_name(there.parent, name)}"
            item = Item(path, data, head["mtime"], spot, head["base"])
            item.again = True
            self.bytes += len(data)
            self._enter(item)
        self._left = False

    def stop(self) -> None:
        """What is not sent stays on the disk for the next start."""
        self._closed = True
        for t in [self._runner, *(i.task for i in self.items)]:
            if t:
                t.cancel()
        items, self.items, self._small, self.bytes = self.items, [], [], 0
        for i in items:
            if not i.done.done():
                i.done.set_exception(Left())  # a program changing the file must not wait for ever
