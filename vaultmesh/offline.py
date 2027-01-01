"""Files kept on this computer so they open without internet. They are stored exactly as Telegram has them: sealed
files stay sealed, in blocks encrypted for this computer. Whole parts are kept, one file each, and a download that was interrupted continues."""

import asyncio
import hashlib
import os
import shutil
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .chunks import digest, rows, whole
from .manifest import Manifest, Node
from .sealing import BLOCK, PAYLOAD

SPARE = 1 << 30      # never fill the disk completely
AT_ONCE = 6
BOX = 28             # what encryption adds to each block


def _name(part: dict) -> str:
    return f"{part['c']}_{part['m']}.box".replace(":", "~")  # a storage's name ends with a colon, see fleet.py


def _blocks(part: dict) -> int:
    return (whole(part) - 1) // (PAYLOAD if "s" in part else BLOCK) + 1


class Offline:
    def __init__(self, engine, root: Path):
        self.e, self.m, self.root = engine, engine.manifest, root
        self.busy: dict | None = None
        self._key = AESGCM(bytes.fromhex(engine.config["disk_key"]))
        self._ready = self._look()
        self._lock = asyncio.Lock()

    def _look(self) -> dict[str, int]:
        return {f.name: f.stat().st_size for f in self.root.glob("*") if f.suffix != ".partial"} if self.root.exists() else {}

    @property
    def held(self) -> int:
        return sum(self._ready.values())

    def pins(self) -> list[str]:
        return self.m.local("offline", [])

    def pin(self, node: Node, on: bool) -> None:
        rest = [i for i in self.pins() if i != node.id]
        self.m.set_local("offline", [*rest, node.id] if on else rest)

    @staticmethod
    def chosen(node: Node, manifest: Manifest, pins: set[str]) -> bool:
        up = node
        while pins and up and up.id not in pins and up.id != "root":
            up = manifest.by_id(up.parent)
        return up is not None and up.id in pins

    def state(self, node: Node, manifest: Manifest, chosen: bool | None = None) -> str:
        """Empty when not chosen, waiting until every byte is here, then here."""
        if chosen is None:
            chosen = self.chosen(node, manifest, set(self.pins()))
        if not chosen:
            return ""
        return "here" if all(_name(p) in self._ready for f in manifest.subtree(node) for p in f.parts) else "waiting"

    def has(self, part: dict) -> bool:
        return _name(part) in self._ready

    async def block(self, part: dict, index: int) -> bytes | None:
        if _name(part) not in self._ready:
            return None

        def get() -> bytes:
            with open(self.root / _name(part), "rb") as f:
                return self._read(f, _name(part), index)
        try:
            return await asyncio.to_thread(get)
        except (OSError, InvalidTag):  # removed or changed behind our back
            self._ready.pop(_name(part), None)
            return None

    def _read(self, f, name: str, index: int) -> bytes:
        f.seek(index * (BLOCK + BOX))
        raw = f.read(BLOCK + BOX)
        return self._key.decrypt(raw[:12], raw[12:], f"{name}:{index}".encode()) if raw else b""

    def _boxed(self, name: str, index: int, data: bytes) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._key.encrypt(nonce, data, f"{name}:{index}".encode())

    async def tend(self) -> None:
        """Fetch what is missing, drop what is no longer wanted."""
        async with self._lock:
            wanted: dict[str, tuple[dict, str]] = {}
            for i in self.pins():
                n = self.m.by_id(i)
                if n is None or n.dead:
                    continue
                for f in self.m.subtree(n):
                    wanted |= {_name(p): (p, f.name) for p in f.parts}
            for f in list(self.root.glob("*")) if self.root.exists() else []:
                if f.name.removesuffix(".partial") not in wanted:
                    self._ready.pop(f.name, None)
                    f.unlink(missing_ok=True)
            missing = [w for name, w in wanted.items() if name not in self._ready]
            total, done = sum(whole(p) for p, _ in missing), 0
            if not missing or self.e.offline or not self.e.in_hours():
                return
            self.root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < total + SPARE:
                raise OSError(f"There is not enough free space to keep {total / (1 << 30):.1f} GB on this computer.")
            try:
                for part, title in missing:
                    self.busy = {"name": title, "done": done, "total": total}
                    await self._fetch(part, done)
                    done += whole(part)
            finally:
                self.busy = None
                self.e.revision += 1  # the list shows what is here
                self.e.emit()

    async def _fetch(self, part: dict, base: int) -> None:
        tmp, count = self.root / f"{_name(part)}.partial", _blocks(part)
        at = min(tmp.stat().st_size // (BLOCK + BOX) if tmp.exists() else 0, count - 1)

        async def one(i: int) -> bytes:
            await self.e.cargo.down.wait(BLOCK)
            return await self.e.carrier.block(part["c"], part["m"], i)
        with open(tmp, "ab") as f:
            f.truncate(at * (BLOCK + BOX))
            while at < count:
                many = [asyncio.ensure_future(one(i)) for i in range(at, min(count, at + AT_ONCE))]
                try:
                    data = b"".join(self._boxed(_name(part), at + i, d) for i, d in enumerate(await asyncio.gather(*many)))
                finally:
                    for t in many:
                        t.cancel()
                await asyncio.to_thread(f.write, data)
                at += len(many)
                if self.busy:
                    self.busy["done"] = min(base + at * BLOCK, self.busy["total"])
                    self.e.emit()
        if "s" not in part and not await asyncio.to_thread(self._intact, tmp, part):
            tmp.unlink()
            raise OSError("A downloaded file did not match its fingerprint. It will be fetched again.")
        tmp.replace(self.root / _name(part))
        self._ready[_name(part)] = (self.root / _name(part)).stat().st_size

    async def move(self, root: Path) -> None:
        async with self._lock:
            if self.root.exists() and self.root != root:
                root.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(shutil.move, self.root, root)
            self.root = root
            self._ready = self._look()

    async def clear(self) -> None:
        self.m.set_local("offline", [])
        await self.tend()

    def _intact(self, path: Path, part: dict) -> bool:
        table = [(h, n) for h, n, _ in rows(part)] if "b" in part else []  # never compressed when unsealed
        whole_hash, skip, buf = hashlib.sha256(), part.get("at", 0), bytearray()
        with open(path, "rb") as f:
            for i in range(_blocks(part)):
                data = self._read(f, _name(part), i)
                whole_hash.update(data)
                buf += data[skip:]
                skip = max(0, skip - len(data))
                while table and len(buf) >= table[0][1]:
                    h, n = table.pop(0)
                    if digest(bytes(buf[:n])) != h:
                        return False
                    del buf[:n]
        return not table and ("h" not in part or whole_hash.hexdigest()[:32] == part["h"])
