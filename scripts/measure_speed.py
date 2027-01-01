"""Time user operations without a real account. Run with uv run python -m scripts.measure_speed."""

import asyncio
import json
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

from vaultmesh.engine import Engine
from vaultmesh.sealing import BLOCK
from vaultmesh.server import Server


async def measure(root):
    e = Engine(root, demo=True)
    await e.start()
    e._chores.cancel()
    report = {}
    delay = 0.1
    checks = 0
    exists, block = e.carrier.exists, e.carrier.block

    async def check(*args):
        nonlocal checks
        checks += 1
        await asyncio.sleep(delay)
        return await exists(*args)

    async def download(*args):
        await asyncio.sleep(delay)
        return await block(*args)

    async def source(data):
        yield data

    try:
        e.carrier.exists, e.carrier.block = check, download
        batch = [(f"/docs/{i}.txt", bytes([i]) * 2048, 2048, 1e9) for i in range(40)]
        start = perf_counter()
        async with e.together(batch):
            for path, data, size, stamp in batch:
                await e.receive(path, source(data), size, stamp)
        report["pack_ms"] = round(1000 * (perf_counter() - start))
        report["existence_requests"] = checks
        data = b"".join(bytes([i]) * BLOCK for i in range(16))
        n = await e.receive("/film.mp4", source(data), len(data))
        e.cache.clear()
        start = perf_counter()
        assert b"".join([d async for d in e.read(n, 0, 4 * BLOCK)]) == data[:4 * BLOCK]
        report["cold_2_mib_ms"] = round(1000 * (perf_counter() - start))
        m = e.manifest
        m.mkdir("/sample")
        with m._tx():
            for i in range(2000):
                m.put(f"/sample/{i}.mp4", len(data), n.parts)
        e.offline_files.pin(m.need("/sample"), True)
        server = Server(e)
        times = []
        for _ in range(7):
            start = perf_counter()
            response = await server.list(SimpleNamespace(query={"path": "/sample"}))
            times.append(perf_counter() - start)
            assert len(json.loads(response.body)["rows"]) == 2000
        report["list_2000_ms"] = round(1000 * median(times), 1)
        times = []
        for _ in range(7):
            start = perf_counter()
            e._reindex()
            times.append(perf_counter() - start)
        report["index_2000_ms"] = round(1000 * median(times), 1)
        return report
    finally:
        await e.stop()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(asyncio.run(measure(Path(folder))), indent=2))
