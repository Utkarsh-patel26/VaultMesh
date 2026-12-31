"""Use a real server as the only storage, through rclone: uv run python scripts/check_storage.py REMOTE:FOLDER ...

The remotes come from rclone's configuration or from RCLONE_CONFIG_* variables. The folder must exist and be empty; it is left empty."""

import asyncio
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vaultmesh import providers, tools  # noqa: E402
from vaultmesh.engine import Engine  # noqa: E402


async def stream(data, step=300_000):
    for i in range(0, len(data), step):
        yield data[i:i + step]


async def aboard(root, remote):
    e = Engine(root, demo=True)
    e.config.update(auto_mount=False)
    e.carrier = await providers.make(root, "rclone", {"remote": remote})
    e.user = {"id": 0, "name": "check", "username": "", "phone": ""}
    await e._aboard()
    return e


async def content(e, path, a=0, b=None):
    n = e.manifest.need(path)
    return b"".join([c async for c in e.read(n, a, n.size if b is None else b)])


async def check(remote):
    data, began = random.Random(3).randbytes(9_000_000), time.monotonic()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        one = await aboard(Path(tmp) / "one", remote)
        try:
            await one.receive("/film.bin", stream(data), len(data))
            for i in range(5):
                await one.receive(f"/small/{i} é.txt", stream(f"note {i}".encode()), 6)
            assert await content(one, "/film.bin") == data
            assert await content(one, "/film.bin", 5_000_001, 5_000_100) == data[5_000_001:5_000_100]
            edited = data[:4_000_000] + b"changed" + data[4_000_000:]
            await one.receive("/film.bin", stream(edited), len(edited))
            assert await content(one, "/film.bin") == edited
            await one.exchange()
        finally:
            await one.stop()
        one = await aboard(Path(tmp) / "one", remote)  # the same computer, started again
        try:
            assert await content(one, "/film.bin") == edited
            assert await content(one, "/small/3 é.txt") == b"note 3"
        finally:
            names = await one.carrier.blobs.list() if hasattr(one.carrier, "blobs") else []
            for name in names:
                await one.carrier.blobs.delete(name)
            await one.stop()
    print(f"ok     {remote.split(':')[0]}: stored, read, changed, started again, {len(names)} objects, {time.monotonic() - began:.0f} s", flush=True)


async def main():
    if not tools.rclone_path(Path(".")):
        sys.exit("rclone is missing: uv run vaultmesh setup")
    results = await asyncio.gather(*(check(r) for r in sys.argv[1:]), return_exceptions=True)
    for remote, r in zip(sys.argv[1:], results, strict=True):
        if isinstance(r, BaseException):
            print(f"FAILED {remote}: {type(r).__name__}: {r}")
    sys.exit(any(isinstance(r, BaseException) for r in results) or not results)


if __name__ == "__main__":
    asyncio.run(main())
