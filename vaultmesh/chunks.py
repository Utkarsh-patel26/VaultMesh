"""Cutting files into blocks by their content, so equal pieces are stored once.

The bytes themselves decide where to cut. Inserting a byte moves only the cuts around it, so an edited file shares most of
its blocks with its earlier version. Media and very large files get even cuts: they are replaced, not edited.

A part with a table (`b`) is a run of blocks inside one message: `at` is where it starts, `w` how much that message
holds, both before sealing. Table rows are 16 bytes of SHA-256, 3 bytes of size and 3 bytes of stored size; a smaller
stored size means the block is compressed with Zstandard.
"""

import asyncio
import base64
import hashlib
import json
from bisect import bisect_left
from collections.abc import AsyncIterator, Iterator

import zstandard

ROW = 22
DAMAGED = "Stored data is damaged."
WINDOW = 8
LEAST, USUAL_BITS, MOST = 256 << 10, 20, 4 << 20   # cuts fall about 1 MB apart
EVEN = 8 << 20
# Never change this number or the ones above: new uploads would stop matching what is already stored.
_ODD = 0x9E3779B97F4A7C15
_RARE = 1 << (64 - USUAL_BITS)


def _cuts(data: memoryview) -> list[int]:
    """Offsets just after every window of 8 bytes whose hash is rare enough."""
    import numpy as np

    found = []
    for off in range(WINDOW):  # each pass looks at every eighth window, which needs no copying
        n = (len(data) - off) // WINDOW
        if n > 0:
            words = np.frombuffer(data, "<u8", n, off)
            # Minus one: a run of zeros hashes to 0 and must not be a cut at every byte.
            found.append(np.flatnonzero(words * np.uint64(_ODD) - np.uint64(1) < _RARE) * WINDOW + off + WINDOW)
    return np.sort(np.concatenate(found)).tolist() if found else []


async def cut(source: AsyncIterator[bytes], even: bool, limit: int = EVEN) -> AsyncIterator[bytes]:
    """`limit` is the most a message may hold, for the rare case that it is less than a block."""
    usual, most = min(EVEN, limit), min(MOST, limit)
    buf, marks, seen = bytearray(), [], 0  # marks are offsets in buf; `seen` bytes of it were searched

    def ready(end: bool) -> int:
        if even:
            return usual if len(buf) >= usual else len(buf) if end else 0
        i = bisect_left(marks, LEAST)
        if i < len(marks) and marks[i] <= most:
            return marks[i]
        return most if len(buf) >= most else len(buf) if end else 0

    async def search() -> None:
        nonlocal seen
        # No eligible cut ends before LEAST. Keep the overlap across incoming chunks.
        start = max(seen + 1, LEAST) - WINDOW
        if len(buf) >= start + WINDOW:
            with memoryview(buf)[start:] as view:
                found = await asyncio.to_thread(_cuts, view)
            marks.extend(x + start for x in found)
        seen = len(buf)

    async def pieces(end: bool):
        nonlocal seen
        while (n := ready(end)):
            piece = bytes(memoryview(buf)[:n])
            del buf[:n]
            seen = max(0, seen - n)
            marks[:] = [m - n for m in marks if m > n]
            yield piece
    async for data in source:
        buf += data
        if len(buf) - seen >= LEAST:
            if not even:
                await search()
            async for p in pieces(False):
                yield p
    if not even:
        await search()
    async for p in pieces(True):
        yield p


def row(digest: bytes, size: int, stored: int) -> bytes:
    return digest + size.to_bytes(3, "big") + stored.to_bytes(3, "big")


def rows(part: dict) -> Iterator[tuple[bytes, int, int]]:
    """(fingerprint, size, stored size) of each block in a part."""
    raw = base64.b64decode(part["b"])
    for i in range(0, len(raw), ROW):
        yield raw[i:i + 16], int.from_bytes(raw[i + 16:i + 19], "big"), int.from_bytes(raw[i + 19:i + 22], "big")


def digest(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()[:16]


def whole(part: dict) -> int:
    """How many bytes the message holds, before sealing."""
    return part.get("w", part["n"])


def join(pieces: list[tuple[dict, int, bytes, int, int]]) -> list[dict]:
    """Turn (message, at, fingerprint, size, stored) in file order into parts, one for each unbroken run."""
    parts: list[dict] = []
    end, tables = None, []
    for msg, at, h, size, stored in pieces:
        if parts and end == at and parts[-1]["c"] == msg["c"] and parts[-1]["m"] == msg["m"]:
            parts[-1]["n"] += size
            tables[-1].append(row(h, size, stored))
        else:
            tables.append([row(h, size, stored)])
            parts.append({k: msg[k] for k in ("u", "c", "m", "o", "s", "k", "w") if k in msg} | {"at": at, "n": size})
        end = at + stored
    for p, t in zip(parts, tables, strict=True):
        p["b"] = base64.b64encode(b"".join(t)).decode()
    return parts


class Index:
    """Where each known block is stored. Built from the file list when needed."""

    def __init__(self) -> None:
        self._at: dict[tuple, tuple] = {}

    @staticmethod
    def _key(h: bytes, size: int, chat: str, key: str) -> tuple:
        return h, size, chat, key

    def add(self, parts: list[dict]) -> None:
        for p in parts:
            if "b" not in p or not p.get("o"):
                continue
            msg, at = {k: p[k] for k in ("u", "c", "m", "o", "s", "k", "w") if k in p}, p["at"]
            for h, size, stored in rows(p):
                self._at.setdefault(self._key(h, size, p["c"], p.get("k", "")), (msg, at, h, size, stored))
                at += stored

    def find(self, h: bytes, size: int, chat: str, key: str) -> tuple | None:
        return self._at.get(self._key(h, size, chat, key))

    def drop(self, refs: set[tuple[str, int]]) -> None:
        """These messages are gone or about to go."""
        self._at = {k: v for k, v in self._at.items() if (v[0]["c"], v[0]["m"]) not in refs}


# ---------------------------------------------------------------- compression

SAMPLE = 64 << 10


def shrink(data: bytes) -> bytes:
    """Compressed if that saves at least 5 %. A sample tells first, because most big files are compressed already."""
    if len(data) < 256:
        return data
    if len(data) > 4 * SAMPLE:
        mid = len(data) // 2
        if len(zstandard.ZstdCompressor(1).compress(data[mid:mid + SAMPLE])) > SAMPLE * 0.97:
            return data
    out = zstandard.ZstdCompressor(3).compress(data)
    return out if len(out) < len(data) * 0.95 else data


def grow(data: bytes, size: int) -> bytes:
    try:
        out = zstandard.ZstdDecompressor().decompress(data, max_output_size=size)
    except zstandard.ZstdError as e:
        raise OSError(DAMAGED) from e
    if len(out) != size:
        raise OSError(DAMAGED)
    return out


# ---------------------------------------------------------------- recipes: how to put a file together, kept with its data

END = b"STOWREC1"


def recipe(about: dict) -> bytes:
    raw = zstandard.ZstdCompressor(3).compress(json.dumps(about, separators=(",", ":")).encode())
    return raw + len(raw).to_bytes(4, "big") + END


def recipe_size(tail: bytes) -> int:
    """Length of a recipe that ends with `tail`, or 0."""
    return int.from_bytes(tail[-12:-8], "big") + 12 if tail[-8:] == END else 0


def read_recipe(raw: bytes) -> dict:
    return json.loads(zstandard.ZstdDecompressor().decompress(raw[:-12], max_output_size=64 << 20))
