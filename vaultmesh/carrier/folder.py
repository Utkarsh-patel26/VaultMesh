import asyncio
from pathlib import Path


class Folder:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root

    async def write(self, name, chunks):
        with await asyncio.to_thread((self.root / name).open, "xb") as f:
            async for chunk in chunks:
                await asyncio.to_thread(f.write, chunk)

    async def read(self, name, offset, length):
        def load():
            with (self.root / name).open("rb") as f:
                f.seek(offset)
                return f.read(length)
        return await asyncio.to_thread(load)

    async def delete(self, name):
        await asyncio.to_thread((self.root / name).unlink, missing_ok=True)

    async def list(self):
        return await asyncio.to_thread(lambda: {p.name for p in self.root.iterdir()})
