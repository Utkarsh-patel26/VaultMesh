"""Several storages at once. Telegram, or whatever was chosen at sign-in, stays the main one and keeps the file list; others join
it. A chat in another storage is written `<storage>:<chat>`, so parts, merging and the drive need to know nothing about this.

Whole messages can be copied to other storages, or cut into pieces of which some may be lost (`erasure.py`). The shared key
`copy:<chat>/<message>` says where: {"h", "size", "to": [[chat, message]], "rs": {"k", "m", "block", "at", "hashes"}}.
Reading falls back to a copy by itself, and a lost or damaged message is stored again from one."""

import asyncio
import hashlib
import json
import secrets
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import suppress

from . import providers, sealing
from .carrier import SNAPSHOT, Gone
from .manifest import Node, ref, upload_id
from .offline import _blocks
from .sealing import BLOCK

MAIN = "main"
REST = 60              # seconds a storage that failed is asked last
PATIENCE = 12          # seconds before a copy is tried instead
SPARE = 1 << 30
BADGE = "vaultmesh-store.json"  # tells one storage from another that happens to be at the same place
LISTS_KEPT = 3
LIST_EVERY = 1800
LOOK_EVERY = 6 * 3600


def where(chat: str) -> tuple[str, str]:
    s, _, inner = chat.rpartition(":")
    return s or MAIN, inner


def name_of(place: tuple[str, int]) -> str:
    return f"copy:{place[0]}/{place[1]}"


def _place(text: str) -> tuple[str, int]:
    chat, _, msg = text.rpartition("/")
    return chat, int(msg)


class Store:
    def __init__(self, sid: str, label: str, carrier=None, path: str = ""):
        self.id, self.label, self.carrier, self.path = sid, label, carrier, path
        self.down_until, self.error, self.free = 0.0, "", None
        self.rate = {"up": 0.0, "down": 0.0}

    @property
    def up(self) -> bool:
        return self.carrier is not None and self.down_until < time.monotonic()

    def fail(self, e: BaseException) -> None:
        self.down_until, self.error = time.monotonic() + REST, str(e) or type(e).__name__

    def saw(self, way: str, size: int, seconds: float) -> None:
        self.down_until, self.error = 0.0, ""
        if size >= 64 << 10:
            now = size / max(seconds, 0.001)
            self.rate[way] = now if not self.rate[way] else self.rate[way] * 0.8 + now * 0.2


class Fleet:
    """A Carrier over the main one and the others. Whatever it does not know goes to the main one."""

    def __init__(self, engine, main):
        self.e, self.main = engine, main
        self.stores: dict[str, Store] = {MAIN: Store(MAIN, "", main)}
        self.busy: dict | None = None
        self._saved = (-1, 0.0)
        self._told: set[str] = set()

    def __getattr__(self, name):
        return getattr(self.main, name)

    @property
    def m(self):
        return self.e.manifest

    # ------------------------------------------------------------ opening and closing

    async def _open(self, sid: str, cfg: dict) -> Store:
        c = await providers.make(self.e.config.root, cfg["name"], cfg["options"])
        try:
            if await self._badge(c) != sid:
                raise OSError("Something else is at that place now. Connect the right disk or folder.")
        except BaseException:
            await c.close()
            raise
        return Store(sid, cfg["label"], c, str(cfg["options"].get("path", "")))

    @staticmethod
    async def _badge(carrier) -> str | None:
        async for f in carrier.media("me", 0):
            if f.name == BADGE:
                return f.caption
        return None

    async def connect(self) -> None:
        """Open what is set up on this computer and not open yet."""
        for sid, cfg in list(self.e.config["stores"].items()):
            s = self.stores.get(sid)
            if s and s.carrier or s and s.down_until > time.monotonic():
                continue
            try:
                self.stores[sid] = await self._open(sid, cfg)
            except Exception as e:  # noqa: BLE001 - a plugin or a disk that is not there
                self.stores[sid] = s = Store(sid, cfg["label"])
                s.fail(e)
        self.e.emit()

    async def add(self, name: str, options: dict, label: str) -> str:
        """Join a storage. One that was used before is recognised and keeps its identity."""
        c = await providers.make(self.e.config.root, name, options)
        try:
            if (sid := await self._badge(c)) is None:
                sid = "x" + secrets.token_hex(3)

                async def once():
                    yield b"{}"
                await c.put("me", BADGE, sid, 2, once())
            if sid in self.e.config["stores"]:
                raise ValueError("That storage is connected already.")
        except BaseException:
            await c.close()
            raise
        label = label.strip()[:60] or str(options.get("path") or options.get("remote") or name)
        self.stores[sid] = Store(sid, label, c, str(options.get("path", "")))
        self.e.config.update(stores=self.e.config["stores"] | {sid: {"name": name, "options": options, "label": label}})
        self.m.share(f"store:{sid}", {"label": label})
        return sid

    async def drop(self, sid: str) -> None:
        if any(where(c)[0] == sid for c, _ in self.m.live_refs()):
            raise ValueError("Files are stored only there. Move them to another storage first.")
        for key, entry in self.m.shared_prefix("copy:").items():
            entry = dict(entry)
            entry["to"] = [p for p in entry.get("to", []) if where(p[0])[0] != sid]
            if "rs" in entry and any(where(p[0])[0] == sid for p in entry["rs"]["at"]):
                self._drop_pieces([p for p in entry.pop("rs")["at"] if where(p[0])[0] != sid])
            self.m.share(f"copy:{key}", entry if entry["to"] or "rs" in entry else None)
        policy = self.m.shared("copies") or {}
        if sid in policy.get("to", []):
            self.m.share("copies", None)
        for key, v in self.m.shared_prefix("place:").items():
            if v == sid:
                self.m.share(f"place:{key}", None)
        self.m.share(f"store:{sid}", None)
        self.e.config.update(stores={k: v for k, v in self.e.config["stores"].items() if k != sid})
        if (s := self.stores.pop(sid, None)) and s.carrier:
            await s.carrier.close()

    async def close(self) -> None:
        for s in self.stores.values():
            if s.carrier:
                with suppress(OSError):
                    await s.carrier.close()

    async def sign_out(self) -> None:
        for sid, s in self.stores.items():
            if sid != MAIN and s.carrier:
                with suppress(OSError):
                    await s.carrier.close()
        await (self.main.sign_out() if hasattr(self.main, "sign_out") else self.main.close())

    # ------------------------------------------------------------ choosing

    def _at(self, chat: str) -> tuple[Store | None, str]:
        sid, inner = where(chat)
        return self.stores.get(sid), inner

    def _awake(self, s: Store | None) -> bool:
        return s is not None and s.up and not (s.id == MAIN and self.e.offline)

    def place(self, path: str, size: int | None = None) -> str:
        """The chat for a new file: the rule of the nearest folder, then the general one, then whatever works."""
        rules, want = self.m.shared_prefix("place:"), None
        node = self.m.find(path.rsplit("/", 1)[0] or "/")
        while node is not None and want is None:
            want = rules.get(node.id)
            node = self.m.by_id(node.parent) if node.parent and node.parent != node.id else None
        want = want or rules.get("") or MAIN
        ready = [s for s in self.stores.values() if self._awake(s) and (s.free is None or s.free > (size or 0) + SPARE)]
        if want == "fast":
            ready.sort(key=lambda s: -(s.rate["up"] or float("inf")))  # one that was never measured is tried
        else:
            ready.sort(key=lambda s: (s.id != want, s.id != MAIN))
        if not ready:
            return "hold"
        if want not in ("fast", ready[0].id) and want not in self._told:
            self._told.add(want)
            self.e.log(f"{self.label(want)} cannot take new files now. They go to {self.label(ready[0].id)}.", error=True)
        elif want == ready[0].id:
            self._told.discard(want)
        return "hold" if ready[0].id == MAIN else f"{ready[0].id}:hold"

    def label(self, sid: str) -> str:
        if sid == MAIN:
            return "Telegram" if not self.e.config["provider"] else "The main storage"
        s = self.stores.get(sid)
        return s.label if s else (self.m.shared(f"store:{sid}") or {}).get("label", "A storage of another computer")

    def readable(self, chat: str, msg: int) -> bool:
        """False when only the main storage has this message and there is no connection."""
        return not self.e.offline or where(chat)[0] != MAIN or self.m.shared(name_of((chat, msg))) is not None

    # ------------------------------------------------------------ reading

    async def _ask(self, chat: str, msg: int, index: int) -> bytes:
        s, inner = self._at(chat)
        if s is None or s.carrier is None:
            raise OSError(f"{self.label(where(chat)[0])} is not connected on this computer." + (f" {s.error}" if s and s.error else ""))
        t0 = time.monotonic()
        try:
            data = await s.carrier.block(inner, msg, index)
        except Gone:
            raise
        except Exception as e:
            if s.id == MAIN:
                raise
            s.fail(e)
            raise OSError(f"{s.label}: {e}") from e  # never a ConnectionError, which would mean that Telegram is gone
        s.saw("down", len(data), time.monotonic() - t0)
        return data

    async def block(self, chat: str, msg: int, index: int) -> bytes:
        entry = self.m.shared(name_of((chat, msg)))
        if not entry:
            return await self._ask(chat, msg, index)
        places = [(chat, msg), *map(tuple, entry.get("to", []))]

        def order(p):
            s = self._at(p[0])[0]
            return not self._awake(s), -(s.rate["down"] if s else 0) / (1 if p == places[0] else 2)  # the original, unless much slower
        first = None
        for p in sorted(places, key=order):
            try:
                async with asyncio.timeout(PATIENCE):
                    return await self._ask(*p, index)
            except (Gone, OSError, TimeoutError) as e:
                first = first or e
        if "rs" in entry:
            return await self._from_pieces(entry, index)
        raise first

    async def _row(self, rs: dict, row: int, want: list[int]) -> dict[int, bytes]:
        """Data blocks `want` of one row, calculated from the others where a piece is missing."""
        k, m, size = rs["k"], rs["m"], rs["block"]

        async def one(i: int) -> bytes | None:
            with suppress(Gone, OSError, TimeoutError):
                async with asyncio.timeout(PATIENCE):
                    data = await self._ask(*rs["at"][i], row)
                    return data if len(data) == size else None
        got = dict(zip(want, await asyncio.gather(*map(one, want)), strict=True))
        if None not in got.values():
            return got
        have = {i: d for i, d in got.items() if d is not None}
        for i in range(k + m):
            if len(have) >= k:
                break
            if i not in got and (d := await one(i)) is not None:
                have[i] = d
        if len(have) < k:
            raise OSError("Too many storages that hold pieces of this file are out of reach.")
        chosen = sorted(have)[:k]

        def solve() -> dict[int, bytes]:
            import numpy as np

            from . import erasure

            decode = erasure._inverse(erasure._matrix(k, m, size)[chosen])
            pieces = [np.frombuffer(have[i], np.uint8) for i in chosen]
            return {i: have.get(i) or erasure._combine(decode[i], pieces) for i in want}
        return await asyncio.to_thread(solve)

    async def _from_pieces(self, entry: dict, index: int) -> bytes:
        rs, start, end = entry["rs"], index * BLOCK, min((index + 1) * BLOCK, entry["size"])
        if start >= end:
            return b""
        if rs["block"] == BLOCK:  # a block of the message is a block of a piece
            row, i = divmod(index, rs["k"])
            return (await self._row(rs, row, [i]))[i][:end - start]
        got = await self._row(rs, 0, list(range(rs["k"])))
        return b"".join(got[i] for i in range(rs["k"]))[start:end]

    # ------------------------------------------------------------ the rest of a Carrier

    async def put(self, chat, name, caption, size, chunks, progress=None) -> int:
        s, inner = self._at(chat)
        if s is None or s.carrier is None:
            raise OSError(f"{self.label(where(chat)[0])} is not connected on this computer.")
        sent, waited, broke = 0, 0.0, False

        async def counted():
            nonlocal sent, waited, broke
            t, broke = time.monotonic(), True
            async for c in chunks:  # neither the speed nor the errors of the source say anything about the storage
                waited += time.monotonic() - t
                sent, broke = sent + len(c), False
                yield c
                t, broke = time.monotonic(), True
            broke = False
        t0 = time.monotonic()
        try:
            msg = await s.carrier.put(inner, name, caption, size, counted(), progress)
        except Exception as e:
            if s.id == MAIN or broke:
                raise
            s.fail(e)
            raise OSError(f"{s.label}: {e}") from e
        s.saw("up", sent, time.monotonic() - t0 - waited)
        return msg

    async def delete(self, chat: str, ids: list[int]) -> None:
        s, inner = self._at(chat)
        if s and s.carrier:
            await s.carrier.delete(inner, ids)
        elif self.m.shared(f"store:{where(chat)[0]}"):
            raise OSError(f"{self.label(where(chat)[0])} is not connected on this computer.")

    async def exists(self, chat: str, ids: list[int]) -> set[int]:
        """When another storage cannot be asked, nothing counts as missing."""
        s, inner = self._at(chat)
        if where(chat)[0] == MAIN:
            return await self.main.exists(chat, ids)
        if s is None or s.carrier is None:
            return set(ids)
        try:
            return await s.carrier.exists(inner, ids)
        except Exception as e:  # noqa: BLE001
            s.fail(e)
            return set(ids)

    async def forward(self, src: str, ids: list[int], dst: str) -> list[int | None]:
        if where(src)[0] == where(dst)[0] == MAIN:
            return await self.main.forward(src, ids, dst)
        raise OSError("Files in another storage cannot be forwarded.")

    async def media(self, chat: str, after: int, only_files: bool = False):
        s, inner = self._at(chat)
        if s and s.carrier:
            async for f in s.carrier.media(inner, after, only_files):
                yield f

    # ------------------------------------------------------------ copying

    async def _message(self, place: tuple[str, int], blocks: int, t=None) -> AsyncIterator[bytes]:
        for i in range(blocks):
            if t:
                await self.e.gate(t)
            await self.e.cargo.down.wait(BLOCK)
            yield await self.block(*place, i)
            if t:
                t.done += BLOCK

    async def _copy(self, place: tuple[str, int], blocks: int, chat: str, t=None, source=None) -> tuple[int, str, int]:
        """Store a message in another chat. Returns its number there, the fingerprint and the size."""
        h, size = hashlib.sha256(), 0

        async def hashed():
            nonlocal size
            async for c in source or self._message(place, blocks, t):
                h.update(c)
                size += len(c)
                yield c
        msg = await self.put(chat, secrets.token_hex(8) + ".bin", f"copy of {place[0]}/{place[1]}", None, hashed())
        return msg, h.hexdigest()[:32], size

    async def _sound(self, place: tuple[str, int], entry: dict) -> bool:
        """Read a copy completely and compare it."""
        h = hashlib.sha256()
        for i in range(max(1, -(-entry["size"] // BLOCK))):
            h.update(await self._ask(*place, i))
        return h.hexdigest()[:32] == entry["h"]

    async def _cut(self, place: tuple[str, int], blocks: int, to: list[str], parity: int, size: int, t=None) -> dict:
        """Store a message as pieces, one in each storage, of which `parity` may be lost."""
        import numpy as np

        from . import erasure

        k, n = len(to) - parity, len(to)
        unit = BLOCK if size > k * BLOCK else -(-size // k)
        queues = [asyncio.Queue(2) for _ in to]
        hashes, whole = [hashlib.sha256() for _ in to], hashlib.sha256()

        async def feed() -> int:
            buf, total = bytearray(), 0

            async def row():
                raw = bytes(buf[:k * unit]).ljust(k * unit, b"\0")
                del buf[:k * unit]
                data = np.frombuffer(raw, np.uint8).reshape(k, unit)
                extra = await asyncio.to_thread(lambda: [erasure._combine(erasure._matrix(k, parity, unit)[i], data) for i in range(k, n)])
                for i, piece in enumerate([*(data[j].tobytes() for j in range(k)), *extra]):
                    hashes[i].update(piece)
                    await queues[i].put(piece)
            async for c in self._message(place, blocks, t):
                whole.update(c)
                total += len(c)
                buf.extend(c)
                while len(buf) >= k * unit:
                    await row()
            if buf:
                await row()
            for q in queues:
                await q.put(None)
            return total

        async def drain(i: int) -> int:
            async def source():
                while (c := await queues[i].get()) is not None:
                    yield c
            return await self.put(f"{to[i]}:hold" if to[i] != MAIN else "hold", secrets.token_hex(8) + ".bin", f"piece of {place[0]}/{place[1]}", None, source())
        jobs = [asyncio.ensure_future(feed()), *(asyncio.ensure_future(drain(i)) for i in range(n))]
        try:
            total, *msgs = await asyncio.gather(*jobs)
        except BaseException:
            for j in jobs:
                j.cancel()
            done = await asyncio.gather(*jobs, return_exceptions=True)
            self._drop_pieces([[f"{s}:hold" if s != MAIN else "hold", d] for s, d in zip(to, done[1:], strict=True) if isinstance(d, int)])
            raise
        return {"h": whole.hexdigest()[:32], "size": total, "rs": {
            "k": k, "m": parity, "block": unit, "at": [[f"{s}:hold" if s != MAIN else "hold", m] for s, m in zip(to, msgs, strict=True)],
            "hashes": [h.hexdigest()[:32] for h in hashes]}}

    def _drop_pieces(self, places: list) -> None:
        self.e.discard([{"c": c, "m": m, "o": 1} for c, m in places], delay=60)

    # ------------------------------------------------------------ pointing files elsewhere

    def repoint(self, old: tuple[str, int], new: tuple[str, int]) -> None:
        """Files use another message with the same bytes from now on. The old one is deleted if it was ours and nothing needs it."""
        parts = []
        for n in self.m.stored():
            if any(ref(p) == old for p in n.parts):
                parts += [p for p in n.parts if ref(p) == old]
                self.m.set_parts(n.id, n.parts, [p | {"c": new[0], "m": new[1], "o": 1, "u": upload_id(p)} if ref(p) == old else p for p in n.parts])
        entry = dict(self.m.shared(name_of(old)) or {})
        if entry:
            entry["to"] = [p for p in entry.get("to", []) if tuple(p) != new]
            self.m.share(name_of(new), entry if entry["to"] or "rs" in entry else None)
            self.m.share(name_of(old), None)
        self.e._purged(self.m.unused(parts))
        self.e._reindex()
        self.e.revision += 1

    async def heal(self, place: tuple[str, int]) -> bool:
        """Store a lost or damaged message again from a sound copy or from its pieces."""
        entry = self.m.shared(name_of(place))
        if not entry:
            return False
        home = self._at(place[0])[0]
        chat = place[0] if self._awake(home) else next((f"{s.id}:hold" if s.id != MAIN else "hold" for s in self.stores.values() if self._awake(s)), None)
        blocks = max(1, -(-entry["size"] // BLOCK))
        sources = [("to", tuple(p)) for p in entry.get("to", [])] + ([("rs", place)] if "rs" in entry else [])
        for kind, p in sources if chat else ():
            async def pieces():
                for i in range(blocks):
                    yield await self._from_pieces(entry, i)

            async def whole(p=p):
                for i in range(blocks):
                    yield await self._ask(*p, i)
            try:
                msg, h, _ = await self._copy(place, blocks, chat, source=pieces() if kind == "rs" else whole())
            except (Gone, OSError, TimeoutError):
                continue
            if h != entry["h"]:
                self._drop_pieces([[chat, msg]])
                continue
            self.repoint(place, (chat, msg))
            self.e.log("A damaged or missing message was stored again from its copy.")
            return True
        return False

    async def heal_all(self) -> dict:
        """Look at every message that has a copy and store the missing ones again."""
        by_chat: dict[str, list[int]] = {}
        for c, m in self.m.live_refs():
            by_chat.setdefault(c, []).append(m)
        fixed = lost = 0
        for chat, ids in by_chat.items():
            alive = set()
            for i in range(0, len(ids), 100):
                try:
                    alive |= await self.exists(chat, ids[i:i + 100])
                except Gone:
                    pass
            for m in set(ids) - alive:
                if await self.heal((chat, m)):
                    fixed += 1
                else:
                    lost += 1
        return {"fixed": fixed, "lost": lost}

    # ------------------------------------------------------------ in the background

    def tidy(self) -> None:
        """Copies of messages that no file needs any more go too."""
        need = self.m.live_refs() | {(c, m) for c, m, _ in self.m.local("discard", [])} | {
            ref(p) for f in self.m.local("flight", {}).values() for p in f["parts"]}
        for key, entry in self.m.shared_prefix("copy:").items():
            if _place(key) not in need:
                self.e._purged([{"c": c, "m": m, "o": 1} for c, m in [*entry.get("to", []), *entry.get("rs", {}).get("at", [])]])
                self.m.share(f"copy:{key}", None)

    def _messages(self) -> list[tuple[tuple[str, int], int, Node]]:
        """Every stored message with its number of blocks and one file it belongs to, smallest first."""
        out = {}
        for n in self.m.stored():
            for p in n.parts:
                out.setdefault(ref(p), (ref(p), _blocks(p), n))
        return sorted(out.values(), key=lambda x: (x[1], x[0]))

    def lacking(self) -> list[tuple]:
        """What the chosen protection still has to do."""
        policy = self.m.shared("copies")
        if not policy:
            return []
        have = self.m.shared_prefix("copy:")
        todo = []
        for place, blocks, n in self._messages():
            entry = have.get(f"{place[0]}/{place[1]}", {})
            if policy["mode"] == "shards":
                if "rs" not in entry:
                    todo.append((place, blocks, n, None))
                continue
            there = {where(place[0])[0], *(where(p[0])[0] for p in entry.get("to", []))}
            todo += [(place, blocks, n, sid) for sid in policy["to"] if sid not in there]
        return todo

    async def tend(self) -> None:
        await self.connect()
        for s in self.stores.values():
            if s.path and s.carrier:
                try:
                    s.free = (await asyncio.to_thread(shutil.disk_usage, s.path)).free
                    if s.down_until and s.down_until < time.monotonic():
                        s.down_until, s.error = 0.0, ""
                except OSError as e:
                    s.fail(e)
        if self.e.locked or self.e.frozen or self.e.config["read_only"]:
            return
        self.tidy()
        if not self.e.in_hours() or self.e._needs_attention():
            return
        try:
            await self._migrate()
            await self._protect()
            await self._look()
            await self._audit()
            await self._save_list()
        finally:
            self.busy = None
            self.e.emit()

    def _begin(self, what: str, n: Node, blocks: int):
        from .engine import Transfer
        t = Transfer(self.m.path_of(n), what, blocks * BLOCK, background=True)
        self.e.transfers[t.id] = t
        return t

    async def _protect(self) -> None:
        todo = self.lacking()
        policy = self.m.shared("copies") or {}
        for i, (place, blocks, n, sid) in enumerate(todo):
            targets = policy["to"] if sid is None else [sid]
            if not all(self._awake(self.stores.get(s)) for s in targets):
                continue
            self.busy = {"what": "copy", "done": i, "total": len(todo)}
            t = self._begin("copy", n, blocks)
            try:
                if sid is None:
                    size = (blocks - 1) * BLOCK + len(await self.block(*place, blocks - 1))
                    fresh = await self._cut(place, blocks, policy["to"], policy["parity"], size, t)
                else:
                    chat = "hold" if sid == MAIN else f"{sid}:hold"
                    msg, h, size = await self._copy(place, blocks, chat, t)
                    fresh = {"h": h, "size": size, "to": [[chat, msg]]}
                entry = self.m.shared(name_of(place)) or {}
                if entry and entry["h"] != fresh["h"]:
                    self._drop_pieces([*fresh.get("to", []), *fresh.get("rs", {}).get("at", [])])
                    self.e.log(f"A stored part of {n.name} differs from its earlier copy. Check it in Health.", error=True)
                    continue
                self.m.share(name_of(place), entry | fresh | {"to": [*entry.get("to", []), *fresh.get("to", [])]})
            finally:
                self.e.transfers.pop(t.id, None)
            if self.e._needs_attention() or not self.e.in_hours():
                return

    async def _migrate(self) -> None:
        job = self.m.local("migrate")
        if not job:
            return
        todo = [x for x in self._messages() if where(x[0][0])[0] == job["from"] and (job["from"] != MAIN or x[0][0] == "hold")]
        chat = "hold" if job["to"] == MAIN else f"{job['to']}:hold"
        for i, (place, blocks, n) in enumerate(todo):
            if not self._awake(self.stores.get(job["to"])):
                return
            self.busy = {"what": "move", "done": i, "total": len(todo)}
            entry = self.m.shared(name_of(place)) or {}
            new = next((tuple(p) for p in entry.get("to", []) if p[0] == chat), None)
            t = self._begin("copy", n, blocks)
            try:
                if new is None:
                    msg, h, size = await self._copy(place, blocks, chat, t)
                    new, entry = (chat, msg), {"h": h, "size": size}
                if not await self._sound(new, entry):  # the original is deleted next, so this has to be certain
                    self._drop_pieces([list(new)])
                    raise OSError(f"The copy in {self.label(job['to'])} came out different. Nothing was deleted.")
                self.repoint(place, new)
            finally:
                self.e.transfers.pop(t.id, None)
            if self.e._needs_attention() or not self.e.in_hours() or not self.m.local("migrate"):
                return
        self.m.set_local("migrate", None)
        self.e.log(f"Everything from {self.label(job['from'])} is in {self.label(job['to'])} now.")

    async def _look(self) -> None:
        """Forget copies that vanished, so they are made again."""
        if self.m.local("copies_seen", 0) > time.time() - LOOK_EVERY:
            return
        entries, by_chat = self.m.shared_prefix("copy:"), {}
        for entry in entries.values():
            for c, m in [*entry.get("to", []), *entry.get("rs", {}).get("at", [])]:
                by_chat.setdefault(c, set()).add(m)
        gone = set()
        for chat, ids in by_chat.items():
            s, ids = self._at(chat)[0], sorted(ids)
            if not self._awake(s):
                continue
            alive = set()
            for i in range(0, len(ids), 100):
                alive |= await self.exists(chat, ids[i:i + 100])
            gone |= {(chat, m) for m in ids if m not in alive}
        for key, entry in entries.items():
            keep = [p for p in entry.get("to", []) if tuple(p) not in gone]
            rs = entry.get("rs")
            if rs and any(tuple(p) in gone for p in rs["at"]):
                self._drop_pieces([p for p in rs["at"] if tuple(p) not in gone])
                rs = None
            if len(keep) < len(entry.get("to", [])) or rs is not entry.get("rs"):
                fresh = {k: v for k, v in entry.items() if k != "rs"} | {"to": keep} | ({"rs": rs} if rs else {})
                self.m.share(f"copy:{key}", fresh if keep or rs else None)
        if gone:
            self.e.log(f"{len(gone)} copies had vanished and are made again.", error=True)
        self.m.set_local("copies_seen", time.time())

    async def _audit(self) -> None:
        """Read copies and pieces again, the longest unread first, within the daily amount set for checks. Bad ones are made again."""
        daily, now = self.e.config["scrub_mb_day"] << 20, time.time()
        purse = self.m.local("copies_purse", {"at": now, "left": daily / 24})
        left = min(purse["left"] + daily * (now - purse["at"]) / 86400, max(daily, 2 << 30))
        entries, seen = self.m.shared_prefix("copy:"), self.m.local("copies_read", {})
        seen = {k: v for k, v in seen.items() if k in entries}
        for key in sorted(entries, key=lambda k: (seen.get(k, 0), k)) if daily else ():
            entry = entries[key]
            if entry["size"] > left or seen.get(key, 0) > now - 86400:
                break
            left -= entry["size"]
            seen[key] = now
            bad = []
            for p, want in [*((p, entry["h"]) for p in entry.get("to", [])), *zip(entry["rs"]["at"], entry["rs"]["hashes"], strict=True)] if "rs" in entry else [
                    (p, entry["h"]) for p in entry.get("to", [])]:
                s, inner = self._at(p[0])
                if not self._awake(s):
                    continue
                h, i = hashlib.sha256(), 0
                try:
                    while data := await self._ask(*p, i):
                        h.update(data)
                        i += 1
                        if len(data) < BLOCK:
                            break
                except Gone:
                    pass
                except OSError:
                    continue
                if h.hexdigest()[:32] != want:
                    bad.append(tuple(p))
            if bad:
                rs = entry.get("rs")
                hurt = rs and any(tuple(p) in bad for p in rs["at"])
                keep = [p for p in entry.get("to", []) if tuple(p) not in bad]
                self._drop_pieces([*bad, *(p for p in (rs["at"] if hurt else []) if tuple(p) not in bad)])
                fresh = {k: v for k, v in entry.items() if k != "rs" or not hurt} | {"to": keep}
                self.m.share(f"copy:{key}", fresh if keep or "rs" in fresh else None)
                self.e.log(f"{len(bad)} copies were damaged and are made again.", error=True)
        self.m.set_local("copies_read", seen)
        self.m.set_local("copies_purse", {"at": now, "left": left})

    async def _save_list(self) -> None:
        """The file list goes to the other storages too: without it copies cannot be used when the account is lost."""
        if self._saved[0] == self.e.revision or self._saved[1] > time.time() - LIST_EVERY:
            return
        data, mark = self.e._pack(), self._account()

        async def once():
            yield data
        for s in list(self.stores.values()):
            if s.id == MAIN or not self._awake(s):
                continue
            try:
                await s.carrier.put("hold", SNAPSHOT, mark, len(data), once())
                old = [f.id async for f in s.carrier.media("hold", 0) if f.name == SNAPSHOT and f.caption == mark]
                await s.carrier.delete("hold", old[:-LISTS_KEPT])
            except Exception as e:  # noqa: BLE001
                s.fail(e)
        self._saved = (self.e.revision, time.time())

    def _account(self) -> str:
        return "list " + hashlib.sha256(f"{self.e.config['account']}/{self.e.config['hold']}".encode()).hexdigest()[:16]

    # ------------------------------------------------------------ after losing the account

    async def recover(self, sid: str, passphrase: str = "") -> dict:
        """Bring files back from the list and copies in a connected storage, when the account they came from is gone."""
        self.e._check_writable()
        s = self.stores.get(sid)
        if s is None or s.carrier is None or sid == MAIN:
            raise ValueError("Connect that storage first.")
        found = [f async for f in s.carrier.media("hold", 0) if f.name == SNAPSHOT]
        if not found:
            raise ValueError("There is no file list in that storage.")
        newest = found[-1]
        raw = b"".join([await s.carrier.block("hold", newest.id, i) for i in range(newest.size // BLOCK + 1)])
        data, master = await asyncio.to_thread(self.e.open_list, raw, passphrase)
        if master and self.e.has_vault and self.e._vault()["id"] != sealing.key_id(master):
            raise ValueError("This drive already has another vault. Bring files back into a new data folder.")
        shared = {k: json.loads(v) for k, v, _ in data["shared"]}
        moved: dict[tuple, tuple | None] = {}
        if newest.caption != self._account():
            wanted = {ref(p) for n in data["nodes"] if not n[9] for p in json.loads(n[5]) if where(p["c"])[0] == MAIN}
            for place in sorted(wanted):
                moved[place] = await self._bring(place, shared.get(name_of(place)))
        nodes, lost = [], []
        for n in data["nodes"]:
            parts = json.loads(n[5])
            if any(moved.get(ref(p), 1) is None for p in parts):
                if not n[9]:
                    lost.append(n[2])
                continue
            nodes.append([*n[:5], json.dumps([p | ({"c": moved[ref(p)][0], "m": moved[ref(p)][1], "o": 1, "u": upload_id(p)} if ref(p) in moved else {}) for p in parts]), *n[6:]])
        keep = [r for r in data["shared"] if not (moved and r[0].startswith(("copy:", "link:", "device:")))]
        if master:
            self.e.config.update(master_key=master.hex())
        self.m.merge(data | {"nodes": nodes, "shared": keep})
        self.m.set_local("dirty", True)
        self.e._changed()
        self.e._check_lock()
        self.e._reindex()
        self.e.log(f"{sum(1 for n in nodes if n[3] == 'f' and not n[9])} file(s) are back from {s.label}." + (f" {len(lost)} had no copy." if lost else ""))
        return {"files": sum(1 for n in nodes if n[3] == "f" and not n[9]), "lost": lost[:200], "lost_count": len(lost)}

    async def _bring(self, place: tuple[str, int], entry: dict | None) -> tuple[str, int] | None:
        for p in (entry or {}).get("to", []):
            s, inner = self._at(p[0])
            if s and s.id != MAIN and s.carrier and p[1] in await s.carrier.exists(inner, [p[1]]):
                return tuple(p)
        if entry and "rs" in entry:
            async def pieces():
                for i in range(max(1, -(-entry["size"] // BLOCK))):
                    yield await self._from_pieces(entry, i)
            with suppress(OSError, Gone):
                msg, h, _ = await self._copy(place, 0, "hold", source=pieces())
                if h == entry["h"]:
                    return "hold", msg
                self._drop_pieces([["hold", msg]])
        return None

    # ------------------------------------------------------------ for the window

    def set_policy(self, mode: str, to: list[str], parity: int = 1) -> None:
        if mode not in ("none", "copy", "shards"):
            raise ValueError("Choose copies or pieces.")
        to = [s for s in dict.fromkeys(to) if s in self.stores]
        if mode == "copy" and not to:
            raise ValueError("Choose where copies go.")
        if mode == "shards" and not (1 <= int(parity) <= len(to) - 2 and len(to) <= 20):
            raise ValueError("Pieces need at least three storages, and at least two more than may fail.")
        self.m.share("copies", None if mode == "none" else {"mode": mode, "to": to, "parity": int(parity)})

    def set_place(self, folder: str, sid: str) -> None:
        if sid and sid not in (MAIN, "fast") and sid not in self.stores:
            raise ValueError("Connect that storage first.")
        self.m.share(f"place:{self.m.need(folder).id if folder else ''}", sid or None)

    def migrate(self, src: str, dst: str) -> None:
        if src == dst or src not in self.stores or dst not in self.stores:
            raise ValueError("Choose two different storages that are connected.")
        self.m.set_local("migrate", {"from": src, "to": dst})

    def brief(self) -> dict:
        """For the state, which is sent often: nothing here reads the file list."""
        return {"up": sum(self._awake(s) for s in self.stores.values()), "count": len(self.stores), "busy": self.busy, "moving": self.m.local("migrate"),
                "down": [self.label(s.id) for s in self.stores.values() if not self._awake(s)]}

    def view(self) -> dict:
        count: dict[str, list[int]] = {}
        for (c, _), blocks, _n in self._messages():
            x = count.setdefault(where(c)[0], [0, 0])
            x[0], x[1] = x[0] + 1, x[1] + blocks * BLOCK
        copies: dict[str, int] = {}
        for entry in self.m.shared_prefix("copy:").values():
            for c, _ in [*entry.get("to", []), *entry.get("rs", {}).get("at", [])]:
                copies[where(c)[0]] = copies.get(where(c)[0], 0) + 1
        known = [*self.stores, *(k for k in self.m.shared_prefix("store:") if k not in self.stores)]
        places = {k: v for k, v in self.m.shared_prefix("place:").items()}
        rows = []
        for sid in known:
            s = self.stores.get(sid)
            rows.append({"id": sid, "label": self.label(sid), "here": s is not None, "up": self._awake(s), "error": s.error if s else "",
                         "free": s.free if s else None, "files": count.get(sid, [0, 0])[0], "bytes": count.get(sid, [0, 0])[1], "copies": copies.get(sid, 0),
                         "rate_up": round(s.rate["up"]) if s else 0, "rate_down": round(s.rate["down"]) if s else 0})
        return {"rows": rows, "copies": self.m.shared("copies"), "left": len(self.lacking()), "moving": self.m.local("migrate"), "busy": self.busy,
                "default": places.pop("", MAIN), "folders": [{"path": self.m.path_of(n), "to": v} for k, v in places.items() if (n := self.m.by_id(k)) and not n.dead]}
