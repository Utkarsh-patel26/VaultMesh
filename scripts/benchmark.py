"""Run from the project root with python -m scripts.benchmark."""

import asyncio
import json
import tempfile
from pathlib import Path
from time import perf_counter

from vaultmesh.carrier.local import LocalCarrier
from vaultmesh.sealing import BLOCK


async def benchmark(seconds=55, blocks=8):
    if blocks < 1 or seconds < 0:
        raise ValueError("Choose at least one block and a nonnegative duration")
    chunks = [bytes([i % 256]) * BLOCK for i in range(blocks)]

    async def source():
        for chunk in chunks:
            yield chunk

    upload = download = listing = 0.0
    samples = listed = 0
    with tempfile.TemporaryDirectory(prefix="vaultmesh-bench-") as folder:
        carrier = LocalCarrier(Path(folder))
        deadline = perf_counter() + seconds
        while True:
            start = perf_counter()
            msg = await carrier.put("hold", "sample.bin", "", blocks * BLOCK, source())
            written = perf_counter()
            for i, chunk in enumerate(chunks):
                if await carrier.block("hold", msg, i) != chunk:
                    raise OSError("Download verification failed")
            read = perf_counter()
            count = sum([1 async for _ in carrier.media("hold", 0)])
            end = perf_counter()
            samples += 1
            if count != samples:
                raise OSError("Listing verification failed")
            upload += written - start
            download += read - written
            listing += end - read
            listed += count
            if end >= deadline:
                break
            # Bound temporary disk use and exclude cooldown from measured rates.
            await asyncio.sleep(min(1, deadline - end))
        await carrier.close()
    mib = samples * blocks * BLOCK / (1 << 20)
    return {"samples": samples, "upload_mib_s": mib / upload, "download_mib_s": mib / download,
            "listed_items_s": listed / listing}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(benchmark()), indent=2))
