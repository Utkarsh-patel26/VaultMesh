"""The real rclone against our WebDAV endpoint, configured exactly as the mount configures it."""

import asyncio
import os
import random
import sys

import pytest

from vaultmesh import config, tools
from vaultmesh.server import Server

RCLONE = tools.rclone_path(config.home())
pytestmark = pytest.mark.skipif(not RCLONE, reason="run `vaultmesh setup` first")


@pytest.fixture
async def rclone(boat):
    e = await boat()
    s = Server(e)
    await s.start()
    args, env = e.drive.command(RCLONE, "Z:", 1)
    conf = next(a for a in args if a.startswith("--config="))

    async def run(*cmd, ok=True):
        p = await asyncio.create_subprocess_exec(str(RCLONE), *map(str, cmd), conf, env=env, stdout=-1, stderr=-1)
        out, err = await asyncio.wait_for(p.communicate(), 50)
        assert (p.returncode == 0) == ok, err.decode()
        return out
    run.engine = e
    yield run
    await s.stop()


async def test_copy_check_move_delete(rclone, tmp_path):
    src = tmp_path / "src"
    (src / "déjà vu & more").mkdir(parents=True)
    r = random.Random(3)
    for name, size in (("small.txt", 10), ("déjà vu & more/big #1.bin", 5_000_000), ("empty", 0)):
        (src / name).write_bytes(r.randbytes(size))
        os.utime(src / name, (1_600_000_000, 1_600_000_000))
    await rclone("copy", src, "vaultmesh:in")
    await rclone("check", "--download", src, "vaultmesh:in")
    assert all(int(n.mtime) == 1_600_000_000 for n in rclone.engine.manifest.files())
    before = len(rclone.engine.manifest.files())
    assert b"" == await rclone("copy", src, "vaultmesh:in")  # times survive, so nothing is sent twice
    assert not rclone.engine.manifest.trash() and len(rclone.engine.manifest.files()) == before
    await rclone("moveto", "vaultmesh:in", "vaultmesh:out/there")
    assert await rclone("cat", "vaultmesh:out/there/small.txt") == (src / "small.txt").read_bytes()
    big = (src / "déjà vu & more/big #1.bin").read_bytes()
    assert await rclone("cat", "--offset", "4000000", "--count", "777", "vaultmesh:out/there/déjà vu & more/big #1.bin") == big[4000000:4000777]
    await rclone("purge", "vaultmesh:out")
    assert not rclone.engine.manifest.files()


@pytest.mark.skipif(sys.platform != "win32" or not tools.winfsp_installed(), reason="needs WinFsp")
async def test_real_drive_letter(boat):
    e = await boat()
    s = Server(e)
    await s.start()
    src = tools.rclone_path(config.home())
    (e.config.root / "bin").mkdir()
    (e.config.root / "bin" / tools.EXE).write_bytes(src.read_bytes())
    await e.drive.mount()
    try:
        data = random.Random(4).randbytes(3_000_000)
        root = e.drive.mounted + "\\"

        def work():
            os.mkdir(root + "d")
            with open(root + "d\\f.bin", "wb") as f:
                f.write(data)
            os.rename(root + "d\\f.bin", root + "d\\g.bin")
            with open(root + "d\\g.bin", "rb") as f:
                return f.read()
        assert await asyncio.to_thread(work) == data
    finally:
        await e.drive.unmount(force=True)
        await s.stop()
