"""Small files that share a message, holes in files, and drives that show one folder."""

import os
import random
import sys
import time

import pytest
from conftest import read, stream, until

from vaultmesh import holes
from vaultmesh.mount import Files, Window

R = random.Random(3)


def folder(top, many=200):
    top.mkdir()
    out = {}
    for i in range(many):
        f = top / f"d{i % 7}" / f"n{i}.txt"
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(data := R.randbytes(R.randrange(1, 9000)))
        os.utime(f, (time.time() - 100, time.time() - 100))
        out[f"/T/d{i % 7}/n{i}.txt"] = data
    return out


def listed(files, top):
    return [(p, str(top / p[3:]), len(d), 1e9) for p, d in files.items()]


async def everything(e):
    return {e.manifest.path_of(n): await read(e, e.manifest.path_of(n)) for n in e.manifest.files()}


@pytest.mark.parametrize("sealed", [False, True])
async def test_many_small_files_share_messages(boat, tmp_path, sealed, monkeypatch):
    e = await boat()
    if sealed:
        await e.vault_create("long enough")
    files = folder(tmp_path / "here")
    puts, real = [], e.carrier.put

    async def put(chat, name, *a, **k):
        puts.append(name)
        return await real(chat, name, *a, **k)
    monkeypatch.setattr(e.carrier, "put", put)
    await e.backups._one({"id": "x", "from": str(tmp_path / "here"), "to": "/T"})
    assert await everything(e) == files
    assert len(puts) == 1, puts[:5]
    assert not e.manifest.local("flight", {}) and not e.manifest.local("discard", [])
    # one deleted file does not take the others along
    victim = next(iter(files))
    e.manifest.remove(victim)
    await e.empty_trash()
    del files[victim]
    e.cache.clear()
    assert await everything(e) == files
    assert not (await e.verify(["/"]))["damaged"]


@pytest.mark.parametrize("sealed", [False, True])
async def test_a_lost_list_is_rebuilt_from_shared_messages(boat, tmp_path, sealed):
    e = await boat()
    if sealed:
        await e.vault_create("long enough")
    files = folder(tmp_path / "here", 30)
    async with e.together(listed(files, tmp_path / "here")):
        for p, d in files.items():
            await e.receive(p, stream(d), len(d), 1e9)
    e.manifest.db.execute("DELETE FROM nodes WHERE id<>'root'").fetchall()
    e.manifest._stats = None
    assert (await e.rebuild())["found"] == 30
    e.cache.clear()
    assert await everything(e) == files


async def test_a_pack_nobody_used_goes_away(boat, tmp_path):
    e = await boat()
    files = folder(tmp_path / "here", 10)
    with pytest.raises(RuntimeError):
        async with e.together(listed(files, tmp_path / "here")):
            await e.sweep()  # what is on its way is not swept
            assert list((e.carrier.root / "hold").glob("*.bin"))
            raise RuntimeError
    assert not e.manifest.local("flight", {})
    await e.sweep()
    assert not e.manifest.files() and not list((e.carrier.root / "hold").glob("*small*"))


async def test_changed_while_packing(boat, tmp_path):
    e = await boat()
    files = folder(tmp_path / "here", 10)
    rows = listed(files, tmp_path / "here")
    changed = rows[0]
    async with e.together(rows):
        await e.receive(changed[0], stream(b"something else"), 14)
    assert await read(e, changed[0]) == b"something else"


@pytest.mark.parametrize("step", [1, 1000, 65536, 100_003, 1 << 20])
def test_holes(tmp_path, step):
    parts = [os.urandom(100_000), bytes(1_000_000), b"x", bytes(200_000), os.urandom(70_000), bytes(300_000)]
    data = b"".join(parts) if step > 1 else os.urandom(500) + bytes(140_000) + b"y"
    with open(tmp_path / "f", "xb") as f:
        w = holes.Writer(f)
        for i in range(0, len(data), step):
            w.write(data[i:i + step])
        w.close()
    assert (tmp_path / "f").read_bytes() == data


async def test_a_disk_image_takes_little_space_when_saved(boat, tmp_path):
    e = await boat()
    data = os.urandom(300_000) + bytes(60 << 20) + os.urandom(300_000)
    await e.receive("/disk.img", stream(data, 1 << 20), len(data))
    out = tmp_path / "out"
    e.save_copy("/disk.img", str(out))
    await next(t for t in e.transfers.values() if t.kind == "save").task
    assert (out / "disk.img").read_bytes() == data
    if sys.platform == "win32":
        import ctypes
        high = ctypes.c_ulong()
        low = ctypes.windll.kernel32.GetCompressedFileSizeW(str(out / "disk.img"), ctypes.byref(high))
        assert (high.value << 32) + low < 5 << 20
    else:
        assert os.stat(out / "disk.img").st_blocks * 512 < 5 << 20


async def test_a_window_on_one_folder(boat):
    import asyncio
    e = await boat()
    await e.receive("/Films/a.txt", stream(b"abc"), 3)
    files = Files(e, asyncio.get_running_loop())
    w = Window(files, "/Films")

    def use():
        assert w.readdir("/", 0) == [".", "..", "a.txt"] and w.getattr("/a.txt")["st_size"] == 3
        n = w.create("/b.txt", 0o644)
        w.write("/b.txt", b"hello", 0, n)
        w.release("/b.txt", n)
        w.rename("/b.txt", "/c.txt")
        w.mkdir("/sub", 0o755)
        n = w.open("/c.txt", os.O_RDONLY)
        assert w.read("/c.txt", 10, 0, n) == b"hello"
        w.release("/c.txt", n)
        w.unlink("/a.txt")
        assert not hasattr(w, "getxattr") and w.use_ns
    await asyncio.to_thread(use)
    await until(lambda: not e.outbox.waiting() and not files.drafts)
    assert sorted(x.name for x in e.manifest.children(e.manifest.need("/Films").id)) == ["c.txt", "sub"]
    await e.receive("/other.txt", stream(b"1"), 1)
    with pytest.raises(OSError):
        await asyncio.to_thread(w.getattr, "/other.txt")


async def test_fresh_pack_checked_once_and_only_for_this_batch(boat, monkeypatch):
    import asyncio

    e = await boat()
    files = [(f"/{i}.txt", bytes([i]), 1, 1e9) for i in range(20)]
    calls, exists = [], e.carrier.exists

    async def check(chat, ids):
        calls.append((chat, ids))
        await asyncio.sleep(0)
        return await exists(chat, ids)

    monkeypatch.setattr(e.carrier, "exists", check)
    async with e.together(files):
        await asyncio.gather(*(e.receive(p, stream(data), size) for p, data, size, _ in files))
    assert len(calls) == 1
    await e.receive("/later", stream(bytes([1])), 1)
    assert len(calls) == 2


async def test_missing_pack_cannot_be_committed(boat, monkeypatch):
    e = await boat()
    files = [(f"/{i}", bytes([i]), 1, 1e9) for i in range(5)]

    async def gone(chat, ids):
        return set()

    monkeypatch.setattr(e.carrier, "exists", gone)
    with pytest.raises(OSError):
        async with e.together(files):
            await e.receive("/0", stream(bytes([0])), 1)
    assert not e.manifest.files()
