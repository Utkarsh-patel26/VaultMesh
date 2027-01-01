"""Moves file contents between byte streams and a carrier: splitting, sealing, caching, read-ahead."""

import asyncio
import errno
import hashlib
import json
import os
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterator
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import chunks, sealing
from .carrier import MARK, Carrier
from .sealing import BLOCK, PAYLOAD, Opener, Sealer, Tampered, b64, key_id, unb64

PART = int(os.environ.get("VAULTMESH_PART_MB", 1900)) * 1024 * 1024
READ_AHEAD = 5
MEMORY = 48 << 20            # for blocks of films and other large files as they stream by
MEMORY_ENDS = 64 << 20       # for small files, pictures, and the ends of large ones, which a film must not push out
FORGET = 600                 # seconds after which unused blocks leave the memory again
GROWN = 4                    # expanded blocks kept in memory
EVEN_FROM = 2 << 30          # such files are replaced rather than edited, and small blocks would make long lists
EVEN_KINDS = set("mp4 mkv avi mov wmv flv webm m4v 3gp ts m2ts mpg mpeg vob mp3 flac aac ogg opus m4a wma jpg jpeg png gif "
                 "webp heic heif zip rar 7z gz tgz bz2 xz zst cab apk".split())


class Locked(Exception):
    """The file is sealed and this computer does not hold the key."""


@lru_cache(maxsize=16)
def _uncompressed(table: str, total: int) -> bool:
    """Repeated drive reads can address an uncompressed part directly, even in the middle of a film."""
    for _, size, stored in chunks.rows({"b": table}):
        if size != stored:
            return False
        total -= size
    return total == 0


NO_INTERNET = "No internet connection. Only files kept on this computer open now."


class Throttle:
    """Spreads transfers over time. A rate of 0 means no limit."""

    def __init__(self) -> None:
        self.rate = self.moved = 0
        self._free = 0.0

    def set(self, rate: int) -> None:
        self.rate, self._free = rate, 0.0

    async def wait(self, n: int) -> None:
        self.moved += n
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
    """Recent blocks in memory, for a while; the first and last block of files on disk, where Explorer looks for
    icons, thumbnails and video indexes. Sealed blocks are cached sealed."""

    def __init__(self, root: Path, limit: int, key: bytes | None = None):
        self._box = AESGCM(key) if key else None
        self.root, self.limit = root, limit
        self._mem: OrderedDict[tuple, bytes] = OrderedDict()
        self._ends: OrderedDict[tuple, bytes] = OrderedDict()
        self._used: dict[tuple, float] = {}
        self._held = {False: 0, True: 0}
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
        return key in self._mem or key in self._ends or self._name(key) in self._disk

    def get(self, key: tuple) -> bytes | None:
        for store in (self._ends, self._mem):
            if key in store:
                store.move_to_end(key)
                self._used[key] = time.monotonic()
                return store[key]
        name = self._name(key)
        if name in self._disk:
            try:
                data = (self.root / name[:2] / name).read_bytes()
                if self._box:
                    data = self._box.decrypt(data[:12], data[12:], name.encode())
            except (OSError, InvalidTag):
                self.bytes -= self._disk.pop(name)
                return None
            self._disk.move_to_end(name)
            self._keep(key, data, True)
            return data
        return None

    def _keep(self, key: tuple, data: bytes, end: bool) -> None:
        store, most = (self._ends, MEMORY_ENDS) if end else (self._mem, MEMORY)
        self._held[end] += len(data) - len(store.pop(key, b""))
        store[key] = data
        self._used[key] = time.monotonic()
        while self._held[end] > most and len(store) > 1:
            old, gone = store.popitem(last=False)
            self._held[end] -= len(gone)
            self._used.pop(old, None)

    def forget(self) -> None:
        """Give memory back that nobody has asked for in a while."""
        late = time.monotonic() - FORGET
        for key in [k for k, t in self._used.items() if t < late]:
            del self._used[key]
            self._held[False] -= len(self._mem.pop(key, b""))
            self._held[True] -= len(self._ends.pop(key, b""))

    def add(self, key: tuple, data: bytes, on_disk: bool) -> None:
        self._keep(key, data, on_disk)
        if not on_disk or not self.limit:
            return
        name = self._name(key)
        if name in self._disk:
            return
        try:
            f = self.root / name[:2] / name
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            if self._box:
                nonce = os.urandom(12)
                data = nonce + self._box.encrypt(nonce, data, name.encode())
            tmp.write_bytes(data)
            tmp.replace(f)
        except OSError:  # a full disk must not break reading
            return
        self._disk[name] = len(data)
        self.bytes += len(data)
        self.shrink()

    def uploaded(self, key: tuple, data: bytes) -> None:
        """Recent uploads are already available. Retain their ends within the existing memory budget."""
        self._keep(key, data, True)

    def shrink(self) -> None:
        while self.bytes > self.limit and self._disk:
            name, size = self._disk.popitem(last=False)
            (self.root / name[:2] / name).unlink(missing_ok=True)
            self.bytes -= size

    def clear(self) -> None:
        self._mem.clear()
        self._ends.clear()
        self._used.clear()
        self._held = {False: 0, True: 0}
        keep, self.limit = self.limit, 0
        self.shrink()
        self.limit = keep


class Cargo:
    def __init__(self, carrier: Carrier, cache: BlockCache, master: Callable[[], bytes | None],
                 keys: Callable[[str], bytes | None] | None = None):
        self.carrier, self.cache, self.master = carrier, cache, master
        self.keys = keys or (lambda k: m if (m := master()) and key_id(m) == k else None)  # also earlier ones
        self._fetching: dict[tuple, asyncio.Task] = {}
        self._warming: set[asyncio.Task] = set()
        self.up, self.down = Throttle(), Throttle()
        self.neighbours = None  # other computers here, see lan.py
        self.offline = None  # files kept on this computer, see offline.py
        self.reachable = lambda chat, msg: True
        self.part_size = 0            # largest message, 0: PART
        self.index = chunks.Index()
        self._grown: OrderedDict[tuple, bytes] = OrderedDict()

    # ------------------------------------------------------------ out

    async def stow(self, source: AsyncIterator[bytes], total: int | None, path: str, chat: str, seal: bool | bytes,
                   progress: Callable[[int], None] = lambda n: None, *, mtime: float = 0, share: bool = True,
                   held: set | None = None, landed: Callable[[list[dict]], None] = lambda parts: None,
                   confirmed: set = frozenset()) -> list[dict]:
        """Send a stream and return the parts to record. Blocks that are stored already are not sent again; the messages
        they are in go to `held`, which must keep them from being deleted until the parts are recorded. `landed` hears
        about every message that arrived, so they can be used or removed if the rest fails."""
        master = seal if isinstance(seal, bytes) else self.master() if seal else None  # bytes: a folder with its own key
        if seal and master is None:
            raise Locked("Unlock the vault before uploading.")
        key, limit, held = key_id(master) if master else "", min(self.part_size or PART, PART), set() if held is None else held
        even = total is not None and total >= EVEN_FROM or path.rsplit(".", 1)[-1].lower() in EVEN_KINDS
        blocks = chunks.cut(source, even, limit)
        pieces: list[tuple[dict, int, bytes, int, int]] = []  # what the file is made of, in order
        sent: list[dict] = []
        here: dict[tuple, tuple] = {}
        got = saved = 0

        async def unknown() -> tuple[bytes, int, bytes] | None:
            """The next block that has to be sent: its fingerprint, size and what is stored of it."""
            nonlocal got, saved
            async for data in blocks:
                got += len(data)
                h = chunks.digest(data) if len(data) < chunks.LEAST else await asyncio.to_thread(chunks.digest, data)
                old = share and self.index.find(h, len(data), chat, key)
                if old:
                    held.add((old[0]["c"], old[0]["m"]))
                elif master:  # unsealed files stay whole, so they open in any Telegram app
                    old = here.get((h, len(data)))
                if old:
                    pieces.append(old)
                    saved += len(data)
                    progress(min(got, saved + sum(m["w"] for m in sent)))
                    continue
                return h, len(data), await asyncio.to_thread(chunks.shrink, data) if master and not even else data
            if total is not None and got != total:
                raise OSError(f"Upload stopped at {got} of {total} bytes")
            return None

        nxt = await unknown()
        while nxt:
            msg = {"u": uuid.uuid4().hex[:12], "c": chat, "m": 0, "o": 1, "w": 0}
            sealer = Sealer(master) if master else None
            if sealer:
                msg |= {"s": b64(sealer.salt), "k": key}
            end_ = {"recipe": False}

            async def plain(msg=msg, end=end_) -> AsyncIterator[bytes]:
                nonlocal nxt
                while nxt:
                    h, size, data = nxt
                    if msg["w"] and msg["w"] + len(data) > limit:
                        return
                    piece = (msg, msg["w"], h, size, len(data))
                    pieces.append(piece)
                    here[h, size] = piece
                    msg["w"] += len(data)
                    for i in range(0, len(data), BLOCK):
                        await self.up.wait(min(BLOCK, len(data) - i))
                        yield data[i:i + BLOCK]
                    nxt = await unknown()
                if master or any(p[0] is not msg for p in pieces):
                    end["recipe"] = True
                    tail = chunks.recipe({"path": path, "mtime": mtime, "size": got, "parts": chunks.join(pieces)})
                    msg["w"] += len(tail)
                    yield tail

            async def frames(sealer=sealer, plain=plain) -> AsyncIterator[bytes]:
                async for c in plain():
                    for f in sealer.feed(c):
                        yield f
                for f in sealer.finish():
                    yield f

            def note(msg=msg, end=end_) -> str:
                if master:
                    about = {"s": msg["s"], "w": f"{msg['w']:012}", "r": int(end["recipe"]), "u": msg["u"]}
                    return f"s:{sealing.seal_note(master, json.dumps(about).encode())} {MARK}"
                i = len(sent) + 1
                return f"{path[-700:]}\npart {i}{f'/{i}' if nxt is None else ''}{' list' if end["recipe"] else ''}, {msg['w']} bytes, {mtime:.0f} {MARK}"

            name = os.urandom(8).hex() + ".bin" if master else path.rsplit("/", 1)[-1] + (f".{len(sent) + 1:03}" if sent else "")
            base = saved + sum(m["w"] for m in sent)
            msg["m"] = await self.carrier.put(chat, name, note, None, frames() if master else plain(),
                                              lambda n, b=base: progress(min(got, b + n)))
            sent.append(msg)
            landed(chunks.join([p for p in pieces if p[0] is msg]))
        await self.check_shared(chat, held - confirmed if got < chunks.LEAST else held)
        return chunks.join(pieces)

    async def check_shared(self, chat: str, refs: set) -> None:
        if refs:  # another computer may have deleted them while this upload ran
            alive = await self.carrier.exists(chat, [m for _, m in refs])
            if lost := {r for r in refs if r[1] not in alive}:
                self.index.drop(lost)
                raise OSError("Something this file shares with another was deleted meanwhile. Upload it again.")

    async def pack(self, files: list[tuple[str, bytes, float]], chat: str, seal: bool | bytes) -> list[dict]:
        """Put many small files, (path, contents, mtime), in one message. They are not files of the drive yet: storing them
        the ordinary way afterwards finds their contents here and sends nothing. Returns the parts, all in that message."""
        master = seal if isinstance(seal, bytes) else self.master() if seal else None
        if seal and master is None:
            raise Locked("Unlock the vault before uploading.")
        key = key_id(master) if master else ""
        msg, sealer = {"u": uuid.uuid4().hex[:12], "c": chat, "m": 0, "o": 1, "w": 0}, Sealer(master) if master else None
        if sealer:
            msg |= {"s": b64(sealer.salt), "k": key}
        out, about, parts = [], [], []
        for path, data, mtime in files:
            kept = await asyncio.to_thread(chunks.shrink, data) if master else data
            mine = chunks.join([(msg, msg["w"], chunks.digest(data), len(data), len(kept))])
            msg["w"] += len(kept)
            out.append(kept)
            about.append((path, mtime, mine))
            parts += mine
        tail = chunks.recipe({"files": [{"path": p, "mtime": t, "size": m[0]["n"], "parts": m} for p, t, m in about]})
        msg["w"] += len(tail)
        body = b"".join([*out, tail])

        async def plain() -> AsyncIterator[bytes]:
            for i in range(0, len(body), BLOCK):
                await self.up.wait(min(BLOCK, len(body) - i))
                yield body[i:i + BLOCK]

        async def frames() -> AsyncIterator[bytes]:
            async for c in plain():
                for f in sealer.feed(c):
                    yield f
            for f in sealer.finish():
                yield f

        def note() -> str:
            if master:
                return f"s:{sealing.seal_note(master, json.dumps({'s': msg['s'], 'w': f'{msg["w"]:012}', 'r': 1, 'u': msg['u']}).encode())} {MARK}"
            return f"{len(files)} small files\npart 1/1 list, {msg['w']} bytes, {time.time():.0f} {MARK}"
        name = os.urandom(8).hex() + ".bin" if master else f"{len(files)} small files.bin"
        sent = await self.carrier.put(chat, name, note, None, frames() if master else plain(), lambda n: None)
        return [p | {"m": sent, "w": msg["w"]} for p in parts]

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
                    if self.neighbours and (data := await self.neighbours(part, index)) is not None:
                        self.cache.add(key, data, on_disk=index in (0, last))
                        return data
                    if not self.reachable(part["c"], part["m"]):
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

    async def kept(self, chat: str, msg: int, index: int) -> bytes | None:
        """A stored block if it is on this computer already. For neighbours; nothing is downloaded for them."""
        part = {"c": chat, "m": msg}
        if self.offline and self.offline.has(part) and (data := await self.offline.block(part, index)):
            return data
        return self.cache.get((chat, msg, index))

    def close(self) -> None:
        for t in [*self._warming, *self._fetching.values()]:
            t.cancel()

    def _opener(self, part: dict) -> Opener | None:
        if "s" not in part:
            return None
        if (master := self.keys(part["k"])) is None:
            raise Locked("This file is sealed. Unlock the vault to open it.")
        return Opener(master, unb64(part["s"]), chunks.whole(part))

    @staticmethod
    def _spans(p: dict, lo: int, hi: int) -> Iterator[tuple[int, int, tuple | None]]:
        """Where bytes [lo, hi) of a part are in its message. Compressed blocks come whole, with
        (size, first wanted, last wanted) to cut them after expanding."""
        if "b" not in p:
            yield lo, hi, None
            return
        if len(p["b"]) <= 65536 and _uncompressed(p["b"], p["n"]):
            yield p["at"] + lo, p["at"] + hi, None
            return
        at, pos, run = p["at"], 0, None
        for _, size, stored in chunks.rows(p):
            a, b = max(lo, pos) - pos, min(hi, pos + size) - pos
            if a < b and stored == size:
                run = (run[0] if run else at + a, at + b)
            elif a < b:
                if run:
                    yield *run, None
                    run = None
                yield at, at + stored, (size, a, b)
            pos, at = pos + size, at + stored
            if pos >= hi:
                break
        if run:
            yield *run, None

    def _plan(self, parts: list[dict], start: int, end: int) -> list[tuple]:
        """Every transfer unit needed for bytes [start, end): (part, unit size, index, from, to, compressed block)."""
        plan, at = [], 0
        for p in parts:
            if at >= end:
                break
            unit = PAYLOAD if "s" in p else BLOCK
            lo, hi = max(start, at) - at, min(end, at + p["n"]) - at
            if lo < hi:
                for a, b, packed in self._spans(p, lo, hi):
                    plan += [(p, unit, i, a, b, packed) for i in range(a // unit, (b - 1) // unit + 1)]
            at += p["n"]
        return plan

    async def _message(self, part: dict, start: int, end: int) -> AsyncIterator[bytes]:
        """Bytes of a message straight from Telegram, unsealed, without the cache."""
        opener, unit = self._opener(part), PAYLOAD if "s" in part else BLOCK
        for i in range(start // unit, (end - 1) // unit + 1):
            await self.down.wait(BLOCK)
            data = await self.carrier.block(part["c"], part["m"], i)
            if opener:
                data = opener.open(i, data)
            yield data[max(0, start - i * unit): end - i * unit]

    async def verify(self, part: dict) -> bool | None:
        """Download a part and check it against its fingerprints and seal, without the cache.
        None means there is nothing to compare with: an import, or a seal this computer has no key for."""
        if "s" not in part and "h" not in part and "b" not in part:
            return None
        try:
            if "b" in part:
                table, buf = list(chunks.rows(part)), bytearray()
                stored = sum(r[2] for r in table)
                source = self._message(part, part["at"], part["at"] + stored)
                for h, size, n in table:
                    while len(buf) < n:
                        if (more := await anext(source, None)) is None:
                            return False
                        buf += more
                    data = bytes(buf[:n])
                    del buf[:n]
                    if chunks.digest(data if n == size else chunks.grow(data, size)) != h:
                        return False
                return True
            digest, got = hashlib.sha256(), 0
            async for data in self._message(part, 0, part["n"]):
                digest.update(data)
                got += len(data)
            return got == part["n"] and ("h" not in part or digest.hexdigest()[:32] == part["h"])
        except Locked:
            return None
        except Tampered:
            return False
        except OSError as e:
            if str(e) == chunks.DAMAGED:
                return False
            raise

    def warm(self, parts: list[dict], start: int, end: int) -> None:
        """Begin downloading a range somebody is about to read. Errors surface when they do."""
        for p, unit, i, *_ in self._plan(parts, start, end):
            key = (p["c"], p["m"], i)
            if key not in self._fetching and not self.cache.has(key):
                t = asyncio.create_task(self._block(p, i, (chunks.whole(p) - 1) // unit))
                self._warming.add(t)
                t.add_done_callback(lambda t: (self._warming.discard(t), t.cancelled() or t.exception()))

    async def fetch(self, parts: list[dict], start: int, end: int) -> AsyncIterator[bytes]:
        """Yield bytes [start, end). Only read ahead within the requested range."""
        plan = self._plan(parts, start, end)
        openers: dict[tuple, Opener | None] = {}
        for p, *_ in plan:
            if "s" in p and (p["c"], p["m"]) not in openers:
                openers[p["c"], p["m"]] = self._opener(p)
        ahead: list[asyncio.Task] = []
        nxt = served = 0
        pack = bytearray()
        try:
            while served < len(plan):
                p, unit, i, lo, hi, packed = plan[served]
                known = (p["c"], p["m"], lo)
                if packed and not pack and not ahead and known in self._grown:  # small reads come one after another
                    self._grown.move_to_end(known)
                    yield self._grown[known][packed[1]:packed[2]]
                    while served < len(plan) and plan[served][0] is p and plan[served][3] == lo:
                        served += 1
                    nxt = served
                    continue
                while nxt < len(plan) and nxt < served + READ_AHEAD:
                    q, u, j, *_ = plan[nxt]
                    ahead.append(asyncio.create_task(self._block(q, j, (chunks.whole(q) - 1) // u)))
                    nxt += 1
                data = await ahead.pop(0)
                if opener := openers.get((p["c"], p["m"])):
                    data = opener.open(i, data)
                want = min(hi, (i + 1) * unit) - max(lo, i * unit)
                out = data[max(0, lo - i * unit): hi - i * unit]
                if len(out) != want:
                    raise OSError("Telegram returned less data than expected")
                served += 1
                if packed is None:
                    yield out
                    continue
                pack += out
                if len(pack) == hi - lo:
                    whole = self._grown[known] = await asyncio.to_thread(chunks.grow, bytes(pack), packed[0])
                    while len(self._grown) > GROWN:
                        self._grown.popitem(last=False)
                    pack.clear()
                    yield whole[packed[1]:packed[2]]
        finally:
            for t in ahead:
                t.cancel()
