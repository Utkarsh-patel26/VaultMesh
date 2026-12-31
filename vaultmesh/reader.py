"""A stored file as an ordinary seekable binary file, for libraries that expect one. Use it from a worker thread only: every
read waits for the engine loop."""

import asyncio
import io


class StoredFile(io.RawIOBase):
    def __init__(self, engine, node, loop: asyncio.AbstractEventLoop, ahead: int = 1 << 20):
        self._e, self._n, self._loop, self._ahead = engine, node, loop, ahead
        self._at, self._from, self._buf = 0, 0, b""
        self.fetched = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = max(0, offset + (0, self._at, self._n.size)[whence])
        return self._at

    def tell(self) -> int:
        return self._at

    def read(self, n: int = -1) -> bytes:
        n = max(0, self._n.size - self._at) if n is None or n < 0 else max(0, min(n, self._n.size - self._at))
        if not self._from <= self._at or self._at + n > self._from + len(self._buf):
            end = min(self._n.size, self._at + max(n, self._ahead))

            async def get() -> bytes:
                return b"".join([c async for c in self._e.cargo.fetch(self._n.parts, self._at, end)])
            self._buf, self._from = asyncio.run_coroutine_threadsafe(get(), self._loop).result(600), self._at
            self.fetched = max(self.fetched, end)
        i = self._at - self._from
        self._at += n
        return self._buf[i:i + n]

    def readinto(self, b) -> int:
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)
