"""Storage by blocks: cutting, sharing, compression, resuming, and never deleting what something still needs."""

import asyncio
import json
import random

import pytest
from conftest import read, stream

from vaultmesh import cargo, chunks, engine
from vaultmesh.manifest import ref

R = random.Random(7)
BIG = R.randbytes(9_000_000)
TEXT = b"".join(b"%d,row %d,some value\n" % (i, i * 7919 % 10007) for i in range(300_000))


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


def stored(e, chat="hold"):
    return sum(p.stat().st_size for p in (e.carrier.root / chat).glob("*.bin"))


async def cuts(data, step, even=False):
    return [c async for c in chunks.cut(stream(data, step), even)]


@pytest.mark.parametrize("data", [BIG, TEXT, bytes(9_000_000), b"x", b""])
async def test_cuts_do_not_depend_on_how_the_data_arrives(data):
    a = await cuts(data, 100_000)
    assert b"".join(a) == data and a == await cuts(data, 1_000_003) == await cuts(data, 65_536)
    assert all(len(c) <= chunks.MOST for c in a) and all(len(c) >= chunks.LEAST for c in a[:-1])


@pytest.mark.parametrize("sealed", [False, True])
async def test_an_edited_file_sends_only_what_changed(boat, sealed):
    e = await boat()
    if sealed:
        await e.vault_create("long enough")
    await put(e, "/a.bin", BIG)
    before = stored(e)
    new = BIG[:4_000_000] + b"three words added" + BIG[4_000_100:]
    n = await put(e, "/a.bin", new)
    assert stored(e) - before < 5_000_000 and n.size == len(new)
    e.cache.clear()
    assert await read(e, "/a.bin") == new
    for _ in range(30):
        a = R.randrange(len(new))
        b = min(len(new), a + R.randrange(1, 2_000_000))
        assert await read(e, "/a.bin", a, b) == new[a:b]
    assert (await e.verify(["/"]))["damaged"] == []
    (old,) = e.manifest.versions(n.id)
    e.manifest.revert(n.id, old.id)
    assert await read(e, "/a.bin") == BIG


async def test_equal_files_are_stored_once_and_removed_with_the_last(boat):
    e = await boat()
    await put(e, "/one.bin", BIG)
    size = stored(e)
    await put(e, "/two.bin", BIG)
    assert stored(e) == size
    e.manifest.remove("/one.bin")
    await e.empty_trash()
    e.cache.clear()
    assert await read(e, "/two.bin") == BIG
    e.manifest.remove("/two.bin")
    await e.empty_trash()
    assert stored(e) == 0
    await put(e, "/three.bin", BIG)  # what is gone must not be shared again
    e.cache.clear()
    assert await read(e, "/three.bin") == BIG


async def test_sealed_text_is_compressed_and_plain_files_stay_as_they_are(boat):
    e = await boat()
    await put(e, "/t.csv", TEXT)
    (f,) = (e.carrier.root / "hold").glob("*.bin")
    assert f.read_bytes() == TEXT
    await e.vault_create("long enough")
    before = stored(e)
    await put(e, "/t2.csv", TEXT)
    assert stored(e) - before < len(TEXT) / 2
    e.cache.clear()
    assert await read(e, "/t2.csv") == TEXT
    assert await read(e, "/t2.csv", 1_234_567, 1_234_600) == TEXT[1_234_567:1_234_600]


async def test_sending_again_continues_after_what_arrived(boat, monkeypatch):
    monkeypatch.setattr(cargo, "PART", 2_000_000)
    e = await boat()

    async def broken():
        yield BIG[:7_000_000]
        raise ConnectionResetError("gone")
    with pytest.raises(ConnectionResetError):
        await e.receive("/f.bin", broken(), len(BIG))
    arrived = stored(e)
    assert arrived > 3_000_000 and e.manifest.find("/f.bin") is None
    await e.sweep()
    await e.stop()
    e = await boat()  # after a restart too
    await put(e, "/f.bin", BIG)
    assert await read(e, "/f.bin") == BIG
    assert stored(e) < len(BIG) + 1_000_000
    for f in e.manifest.local("flight").values():
        assert f["parts"]


async def test_leftovers_of_a_broken_upload_go_after_a_day(boat, monkeypatch):
    monkeypatch.setattr(cargo, "PART", 1_000_000)
    e = await boat()

    async def broken():
        yield BIG[:3_000_000]
        raise ConnectionResetError("gone")
    with pytest.raises(ConnectionResetError):
        await e.receive("/f.bin", broken(), len(BIG))
    e.transfers.clear()
    await e.sweep()
    assert stored(e)
    monkeypatch.setattr(engine, "FLIGHT_KEPT", -1)
    await e.sweep()
    assert not stored(e) and not e.manifest.local("flight")


async def test_a_running_upload_keeps_the_blocks_it_shares(boat):
    e = await boat()
    await put(e, "/old.bin", BIG)
    gate = asyncio.Event()

    async def slow():
        yield BIG
        await gate.wait()
        yield b"end"
    job = asyncio.create_task(e.receive("/new.bin", slow(), len(BIG) + 3))
    while not any(t.held for t in e.transfers.values()):
        await asyncio.sleep(0.01)
    e.manifest.remove("/old.bin")
    await e.empty_trash()
    gate.set()
    await job
    e.cache.clear()
    assert await read(e, "/new.bin") == BIG + b"end"
    await e.sweep()
    assert await read(e, "/new.bin") == BIG + b"end"


async def test_another_computer_may_still_use_what_is_purged_here(boat):
    a, b = await boat("a"), await boat("b")
    await put(a, "/x.bin", BIG)
    await a.exchange()
    await b.exchange()
    await put(b, "/y.bin", BIG)     # shares everything with x, not published yet
    a.manifest.remove("/x.bin")
    await a.exchange()
    await b.exchange()
    await a.pull()
    await a.empty_trash()
    b.cache.clear()
    assert await read(b, "/y.bin") == BIG
    # purged before the other could say anything: the messages stay for a while
    c = await boat("c")
    await put(c, "/z.bin", BIG)
    await a.pull()
    a.manifest.remove("/y.bin")
    await a.empty_trash()
    await c.exchange()
    await a.sweep()
    c.cache.clear()
    assert await read(c, "/z.bin") == BIG


async def test_sharing_with_a_deleted_message_fails_instead_of_losing_data(boat):
    e = await boat()
    n = await put(e, "/x.bin", BIG)
    await e.carrier.delete("hold", [p["m"] for p in n.parts])
    with pytest.raises(OSError, match="again"):
        await put(e, "/y.bin", BIG)
    await put(e, "/y.bin", BIG)
    e.cache.clear()
    assert await read(e, "/y.bin") == BIG


async def test_shared_blocks_follow_into_a_channel(boat):
    e = await boat()
    await put(e, "/a.bin", BIG)
    await put(e, "/b.bin", BIG[:5_000_000] + b"!" + BIG[5_000_000:])
    e.config.update(folder_channels=True)
    e.manifest.mkdir("/T")
    e.manifest.move("/b.bin", "/T/b.bin")
    await e.harbor.tend_folders()
    n = e.manifest.need("/T/b.bin")
    chat = n.parts[0]["c"]
    assert chat != "hold" and {p["c"] for p in n.parts} == {chat}
    assert len(list((e.carrier.root / chat).glob("*.bin"))) == len({ref(p) for p in n.parts})
    e.cache.clear()
    assert await read(e, "/T/b.bin") == BIG[:5_000_000] + b"!" + BIG[5_000_000:]
    assert await read(e, "/a.bin") == BIG


async def test_older_programs_refuse_the_new_list(boat):
    e = await boat()
    await e.carrier.put("hold", "old", "", None, stream(b"old"))
    e.manifest.put("/old", 3, [{"c": "hold", "m": 1, "n": 3, "o": 1}])
    assert e.manifest.export()["v"] == 1
    await put(e, "/new", b"new")
    assert e.manifest.export()["v"] == 2 and await read(e, "/old") == b"old"
    json.dumps(e.manifest.export())


async def test_damage_is_found(boat):
    e = await boat()
    await put(e, "/x.bin", BIG)
    f = next((e.carrier.root / "hold").glob("*.bin"))
    raw = bytearray(f.read_bytes())
    raw[5_000_000] ^= 1
    f.write_bytes(raw)
    assert (await e.verify(["/"]))["damaged"] == ["/x.bin"]


def test_a_film_does_not_push_small_files_out_of_memory(tmp_path, monkeypatch):
    from vaultmesh import cargo as C
    cache = C.BlockCache(tmp_path / "c", 0)
    cache.add(("h", 1, 0), b"picture", on_disk=True)
    for i in range(300):
        cache.add(("h", 2, i), bytes(1 << 20), on_disk=False)
    assert cache.get(("h", 1, 0)) == b"picture" and sum(map(len, cache._mem.values())) <= C.MEMORY
    monkeypatch.setattr(C, "FORGET", -1)
    cache.forget()
    assert cache.get(("h", 1, 0)) is None and not cache._mem and cache._held == {False: 0, True: 0}
    assert not (tmp_path / "c").exists()  # nothing on the disk unless the owner allows it


async def test_read_starts_requested_blocks_together_but_header_is_cheap(boat, monkeypatch):
    e = await boat()
    data = R.randbytes(cargo.BLOCK * 4)
    await put(e, "/fast.mp4", data)
    e.cache.clear()
    active = peak = calls = 0
    block = e.carrier.block

    async def slow(*args):
        nonlocal active, peak, calls
        calls += 1
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return await block(*args)

    monkeypatch.setattr(e.carrier, "block", slow)
    assert await read(e, "/fast.mp4", 0, 30) == data[:30]
    assert calls == 1
    e.cache.clear()
    assert await read(e, "/fast.mp4") == data
    assert peak == 4


async def test_stopping_an_upload_while_its_blocks_are_being_cut(monkeypatch):
    """The scan runs on another thread and still holds the bytes at that moment."""
    import threading

    import numpy as np

    scanning, go = threading.Event(), threading.Event()

    def slow(view):
        held = np.frombuffer(view, np.uint8)
        scanning.set()
        go.wait(5)
        return [] if len(held) else []
    monkeypatch.setattr(chunks, "_cuts", slow)

    async def work():
        async for _ in chunks.cut(stream(R.randbytes(1 << 20)), False):
            pass
    t = asyncio.create_task(work())
    await asyncio.to_thread(scanning.wait, 5)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    go.set()
