"""Moves file contents between byte streams and a carrier: splitting, sealing, caching, read-ahead."""

import asyncio
import errno
import hashlib
import os
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from .carrier import MARK, Carrier
from .sealing import BLOCK, PAYLOAD, Opener, Sealer, Tampered, b64, key_id, padded_size, sealed_size, unb64

PART = int(os.environ.get("VAULTMESH_PART_MB", 1900)) * 1024 * 1024
READ_AHEAD = 5
MEMORY_BLOCKS = 64


class Locked(Exception):
    """The file is sealed and this computer does not hold the key."""


NO_INTERNET = "No internet connection. Only files kept on this computer open now."


class Throttle:
    """Spreads transfers over time. A rate of 0 means no limit."""

    def __init__(self) -> None:
        self.rate = 0
        self._free = 0.0

    def set(self, rate: int) -> None:
        self.rate, self._free = rate, 0.0

    async def wait(self, n: int) -> None:
        if self.rate:
            now = asyncio.get_running_loop().time()
            start = max(now, self._free)
            self._free = start + n / self.rate
            await asyncio.sleep(start - now)


class Intake:
    """Pull-style reader over an async byte stream."""

    def __init__(self, source: AsyncIterator[bytes]):
        self._it = aiter(source)
        self._left = b""

    async def more(self) -> bool:
        while not self._left:
            try:
                self._left = await anext(self._it)
            except StopAsyncIteration:
                return False
        return True

    async def take(self, limit: int) -> AsyncIterator[bytes]:
        while limit and await self.more():
            out, self._left = self._left[:limit], self._left[limit:]
            limit -= len(out)
            yield out


class BlockCache:
    """All recent blocks in memory; the first and last block of files on disk, where Explorer looks for
    icons, thumbnails and video indexes. Sealed blocks are cached sealed."""

    def __init__(self, root: Path, limit: int):
        self.root, self.limit = root, limit
        self._mem: OrderedDict[tuple, bytes] = OrderedDict()
        self._disk: OrderedDict[str, int] = OrderedDict()
        self.bytes = 0
        if root.exists():
            entries = [(p, p.stat()) for p in root.glob("*/*") if p.suffix != ".tmp"]
            for p, st in sorted(entries, key=lambda e: e[1].st_mtime):
                self._disk[p.name] = st.st_size
                self.bytes += st.st_size

    @staticmethod
    def _name(key: tuple) -> str:
        return hashlib.sha1(":".join(map(str, key)).encode()).hexdigest()

    def has(self, key: tuple) -> bool:
        return key in self._mem or self._name(key) in self._disk

    def get(self, key: tuple) -> bytes | None:
        if key in self._mem:
            self._mem.move_to_end(key)
            return self._mem[key]
        name = self._name(key)
        if name in self._disk:
            try:
                data = (self.root / name[:2] / name).read_bytes()
            except OSError:
                self.bytes -= self._disk.pop(name)
                return None
            self._disk.move_to_end(name)
            self._keep(key, data)
            return data
        return None

    def _keep(self, key: tuple, data: bytes) -> None:
        self._mem[key] = data
        while len(self._mem) > MEMORY_BLOCKS:
            self._mem.popitem(last=False)

    def add(self, key: tuple, data: bytes, on_disk: bool) -> None:
        self._keep(key, data)
        name = self._name(key)
        if not on_disk or not self.limit or name in self._disk:
            return
        try:
            f = self.root / name[:2] / name
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(f)
        except OSError:  # a full disk must not break reading
            return
        self._disk[name] = len(data)
        self.bytes += len(data)
        self.shrink()

    def shrink(self) -> None:
        while self.bytes > self.limit and self._disk:
            name, size = self._disk.popitem(last=False)
            (self.root / name[:2] / name).unlink(missing_ok=True)
            self.bytes -= size

    def clear(self) -> None:
        self._mem.clear()
        keep, self.limit = self.limit, 0
        self.shrink()
        self.limit = keep


class Cargo:
    def __init__(self, carrier: Carrier, cache: BlockCache, master: Callable[[], bytes | None]):
        self.carrier, self.cache, self.master = carrier, cache, master
        self._fetching: dict[tuple, asyncio.Task] = {}
        self._warming: set[asyncio.Task] = set()
        self.up, self.down = Throttle(), Throttle()
        self.offline = None  # files kept on this computer, see offline.py
        self.reachable = lambda: True

    # ------------------------------------------------------------ out

    async def stow(self, source: AsyncIterator[bytes], total: int | None, path: str, chat: str, seal: bool,
                   progress: Callable[[int], None] = lambda n: None, part_size: int = 0) -> list[dict]:
        """Send a stream. Returns the parts to record, or raises and leaves nothing behind."""
        part_size = part_size or PART
        master = self.master() if seal else None
        if seal and master is None:
            raise Locked("Unlock the vault before uploading.")
        intake, parts, sent = Intake(source), [], 0
        count = None if total is None else max(1, -(-total // part_size))
        name = path.rsplit("/", 1)[-1]
        try:
            while (total is None and await intake.more()) or (total is not None and sent < total):
                i = len(parts) + 1
                size = None if total is None else min(part_size, total - sent)
                many = i > 1 or (count or 1) > 1
                note = f"{path}\npart {i}{f'/{count}' if count else ''} {MARK}" if many else f"{path} {MARK}"
                base = sent
                taken, digest = [0], hashlib.sha256()

                async def plain(taken=taken, digest=digest) -> AsyncIterator[bytes]:
                    async for c in intake.take(part_size):
                        await self.up.wait(len(c))
                        taken[0] += len(c)
                        digest.update(c)
                        yield c

                part = {"u": uuid.uuid4().hex[:12], "c": chat, "o": 1}
                if master:
                    sealer = Sealer(master)

                    async def frames(sealer=sealer, plain=plain) -> AsyncIterator[bytes]:
                        async for c in plain():
                            for f in sealer.feed(c):
                                yield f
                        for f in sealer.finish():
                            yield f

                    stored = None if size is None else padded_size(sealed_size(size))
                    part |= {"s": b64(sealer.salt), "k": key_id(master)}
                    part["m"] = await self.carrier.put(chat, os.urandom(8).hex() + ".bin", MARK, stored, frames(),
                                                       lambda n, b=base, t=taken: progress(b + min(n, t[0])))
                else:
                    label = f"{name}.{i:03}" if many else name
                    part["m"] = await self.carrier.put(chat, label, note, size, plain(),
                                                       lambda n, b=base: progress(b + n))
                part["n"], part["h"] = taken[0], digest.hexdigest()[:32]
                parts.append(part)
                sent += taken[0]
                if size is not None and taken[0] != size:
                    raise OSError(f"Upload stopped at {sent} of {total} bytes")
            return parts
        except BaseException:
            if parts:
                await asyncio.shield(self._discard(parts))
            raise

    async def _discard(self, parts: list[dict]) -> None:
        try:
            await self.carrier.delete(parts[0]["c"], [p["m"] for p in parts])
        except Exception:  # noqa: BLE001 - the original failure matters more; `vaultmesh check` finds leftovers
            pass

    # ------------------------------------------------------------ in

    async def _block(self, part: dict, index: int, last: int) -> bytes:
        key = (part["c"], part["m"], index)
        if (hit := self.cache.get(key)) is not None:
            return hit
        task = self._fetching.get(key)
        if task is None:
            async def fetch() -> bytes:
                try:
                    if self.offline and (data := await self.offline.block(part, index)) is not None:
                        self.cache.add(key, data, on_disk=False)
                        return data
                    if not self.reachable():
                        raise OSError(errno.ENETDOWN, NO_INTERNET)
                    await self.down.wait(BLOCK)
                    data = await self.carrier.block(*key)
                    self.cache.add(key, data, on_disk=index in (0, last))
                    return data
                finally:
                    del self._fetching[key]
            task = self._fetching[key] = asyncio.create_task(fetch())
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    def close(self) -> None:
        for t in [*self._warming, *self._fetching.values()]:
            t.cancel()

    async def verify(self, part: dict) -> bool | None:
        """Download a part and check it against its fingerprint and seal, without the cache.
        None means there is nothing to compare with: an import, or a seal this computer has no key for."""
        opener, unit = None, BLOCK
        if "s" in part:
            master = self.master()
            if master is None or key_id(master) != part["k"]:
                return None
            opener, unit = Opener(master, unb64(part["s"]), part["n"]), PAYLOAD
        elif "h" not in part:
            return None
        digest, got = hashlib.sha256(), 0
        for i in range((part["n"] - 1) // unit + 1):
            await self.down.wait(BLOCK)
            data = await self.carrier.block(part["c"], part["m"], i)
            if opener:
                try:
                    data = opener.open(i, data)
                except Tampered:
                    return False
            digest.update(data)
            got += len(data)
        return got == part["n"] and ("h" not in part or digest.hexdigest()[:32] == part["h"])

    def warm(self, parts: list[dict], start: int, end: int) -> None:
        """Begin downloading a range somebody is about to read. Errors surface when they do."""
        at = 0
        for p in parts:
            unit = PAYLOAD if "s" in p else BLOCK
            lo, hi = max(start, at) - at, min(end, at + p["n"]) - at
            for i in range(lo // unit, (hi - 1) // unit + 1) if lo < hi else ():
                key = (p["c"], p["m"], i)
                if key not in self._fetching and not self.cache.has(key):
                    t = asyncio.create_task(self._block(p, i, (p["n"] - 1) // unit))
                    self._warming.add(t)
                    t.add_done_callback(lambda t: (self._warming.discard(t), t.cancelled() or t.exception()))
            at += p["n"]

    async def fetch(self, parts: list[dict], start: int, end: int) -> AsyncIterator[bytes]:
        """Yield bytes [start, end). Read-ahead starts small, so peeking at a header stays cheap."""
        plan, at = [], 0
        for p in parts:
            opener, unit = None, BLOCK
            if "s" in p:
                master = self.master()
                if master is None or key_id(master) != p["k"]:
                    raise Locked("This file is sealed. Unlock the vault to open it.")
                opener, unit = Opener(master, unb64(p["s"]), p["n"]), PAYLOAD
            lo, hi = max(start, at) - at, min(end, at + p["n"]) - at
            if lo < hi:
                plan += [(p, opener, unit, i, lo, hi) for i in range(lo // unit, (hi - 1) // unit + 1)]
            at += p["n"]
        ahead: list[asyncio.Task] = []
        nxt = served = 0
        try:
            while served < len(plan):
                window = 1 if served < 2 else READ_AHEAD
                while nxt < len(plan) and nxt < served + window:
                    p, _, unit, i, _, _ = plan[nxt]
                    ahead.append(asyncio.create_task(self._block(p, i, (p["n"] - 1) // unit)))
                    nxt += 1
                p, opener, unit, i, lo, hi = plan[served]
                data = await ahead.pop(0)
                if opener:
                    data = opener.open(i, data)
                want = min(hi, (i + 1) * unit) - max(lo, i * unit)
                out = data[max(0, lo - i * unit): hi - i * unit]
                if len(out) != want:
                    raise OSError("Telegram returned less data than expected")
                served += 1
                yield out
        finally:
            for t in ahead:
                t.cancel()
