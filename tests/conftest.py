import asyncio
import time

import pytest

from vaultmesh.carrier.local import LocalCarrier
from vaultmesh.engine import Engine


async def stream(data: bytes, step: int = 100_000):
    for i in range(0, len(data), step):
        yield data[i:i + step]


async def read(engine, path, start=0, end=None):
    n = engine.manifest.need(path)
    return b"".join([c async for c in engine.read(n, start, n.size if end is None else end)])


async def until(check, timeout=5):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.02)


@pytest.fixture
async def boat(tmp_path):
    """boat("name") starts an engine; every engine shares one pretend Telegram account."""
    made = []

    async def start(name="one", wrap=lambda c: c):
        root = tmp_path / name
        e = Engine(root, demo=True)
        e.config.update(auto_mount=False)
        e.carrier = wrap(LocalCarrier(tmp_path / "telegram"))
        e.user = {"id": 0, "name": name, "username": "", "phone": ""}
        await e._aboard()
        e._chores.cancel()  # tests decide when things happen
        made.append(e)
        return e
    yield start
    for e in made:
        await e.stop()
