"""Files kept on this computer so they open without internet. They are stored exactly as Telegram has them: sealed
files stay sealed. Whole parts are kept, one file each, and a download that was interrupted continues."""

import asyncio
import hashlib
import shutil
from pathlib import Path

from .chunks import digest, rows, whole
from .manifest import Manifest, Node
from .sealing import BLOCK, PAYLOAD

SPARE = 1 << 30      # never fill the disk completely
AT_ONCE = 6


def _name(part: dict) -> str:
    return f"{part['c']}_{part['m']}"


def _blocks(part: dict) -> int:
    return (whole(part) - 1) // (PAYLOAD if "s" in part else BLOCK) + 1


class Offline:
    def __init__(self, engine, root: Path):
        self.e, self.m, self.root = engine, engine.manifest, root
        self.busy: dict | None = None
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

    def state(self, node: Node, manifest: Manifest) -> str:
        """"" when not chosen, "waiting" until every byte is here, then "here"."""
        pins, up = set(self.pins()), node
        while pins and up and up.id not in pins and up.id != "root":
            up = manifest.by_id(up.parent)
        if not pins or up is None or up.id not in pins:
            return ""
        return "here" if all(_name(p) in self._ready for f in manifest.subtree(node) for p in f.parts) else "waiting"

    def has(self, part: dict) -> bool:
        return _name(part) in self._ready

    async def block(self, part: dict, index: int) -> bytes | None:
        if _name(part) not in self._ready:
            return None

        def get() -> bytes:
            with open(self.root / _name(part), "rb") as f:
                f.seek(index * BLOCK)
                return f.read(BLOCK)
        try:
            return await asyncio.to_thread(get)
        except OSError:  # removed behind our back
            self._ready.pop(_name(part), None)
            return None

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
            if not missing or self.e.offline:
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
        at = min(tmp.stat().st_size // BLOCK if tmp.exists() else 0, count - 1)

        async def one(i: int) -> bytes:
            await self.e.cargo.down.wait(BLOCK)
            return await self.e.carrier.block(part["c"], part["m"], i)
        with open(tmp, "ab") as f:
            f.truncate(at * BLOCK)
            while at < count:
                many = [asyncio.ensure_future(one(i)) for i in range(at, min(count, at + AT_ONCE))]
                try:
                    data = b"".join(await asyncio.gather(*many))
                finally:
                    for t in many:
                        t.cancel()
                await asyncio.to_thread(f.write, data)
                at += len(many)
                if self.busy:
                    self.busy["done"] = min(base + at * BLOCK, self.busy["total"])
                    self.e.emit()
        if "s" not in part and not await asyncio.to_thread(_intact, tmp, part):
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


def _intact(path: Path, part: dict) -> bool:
    with open(path, "rb") as f:
        if "b" in part:  # never compressed when unsealed
            f.seek(part["at"])
            return all(digest(f.read(n)) == h for h, n, _ in rows(part))
        return "h" not in part or hashlib.file_digest(f, "sha256").hexdigest()[:32] == part["h"]
