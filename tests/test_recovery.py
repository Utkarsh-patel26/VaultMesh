"""Drills: what happens when something is lost, damaged or interrupted."""

import asyncio
import random
import sqlite3
import time

import pytest
from conftest import read, stream

from vaultmesh import cargo, sealing
from vaultmesh.carrier import SNAPSHOT
from vaultmesh.manifest import Manifest

R = random.Random(3)
BIG = R.randbytes(5_000_000)


async def put(e, path, data=b"hello"):
    return await e.receive(path, stream(data), len(data), 1_700_000_000)


def tree(e):
    return sorted(e.manifest.path_of(n) for n in e.manifest.files())


@pytest.mark.parametrize("sealed", [False, True])
async def test_the_list_comes_back_from_the_messages(boat, monkeypatch, sealed):
    a = await boat("a")
    if sealed:
        await a.vault_create("long enough")
    await put(a, "/docs/one.txt", b"one")
    await put(a, "/docs/big.bin", BIG)
    await put(a, "/docs/edited.bin", BIG[:3_000_000] + b"new" + BIG[3_000_000:])
    monkeypatch.setattr(cargo, "PART", 2_000_000)
    other = R.randbytes(5_000_000)
    await put(a, "/split.bin", other)
    await put(a, "/docs/one.txt", b"two")
    await a.exchange()
    names, vault, master = tree(a), a.manifest.shared("vault"), a.config["master_key"]
    await a.carrier.delete("hold", await a.carrier.snapshots(0))  # the only list
    b = await boat("b")
    assert tree(b) == []
    if sealed:
        b.config.update(master_key=master)
        b.manifest.share("vault", vault)
        b._check_lock()
    assert (await b.rebuild())["found"] == 5
    assert tree(b) == names
    assert await read(b, "/docs/one.txt") == b"two" and await read(b, "/docs/big.bin") == BIG
    assert await read(b, "/docs/edited.bin") == BIG[:3_000_000] + b"new" + BIG[3_000_000:]
    assert await read(b, "/split.bin") == other
    n = b.manifest.need("/docs/one.txt")
    assert n.mtime == 1_700_000_000 and len(b.manifest.versions(n.id)) == 1
    assert (await b.rebuild())["found"] == 0
    await b.exchange()


async def test_a_damaged_list_on_telegram_does_not_stop_a_rebuild(boat):
    a = await boat("a")
    await put(a, "/x", b"x")
    await a.carrier.put("hold", SNAPSHOT, "#stow", None, stream(b"STOW1\nnonsense"))
    b = await boat("b")
    assert b.sync_error
    assert (await b.rebuild())["found"] == 1
    await b.exchange()
    assert not b.sync_error and await read(b, "/x") == b"x"


async def test_the_key_can_be_replaced(boat):
    a, b = await boat("a"), await boat("b")
    await a.vault_create("long enough")
    key = await a.vault_recovery_key("long enough")
    await put(a, "/s.bin", BIG)
    await put(a, "/t.txt", b"text")
    await a.exchange()
    await b.pull()
    await b.vault_unlock("long enough")
    first = a.manifest.shared("vault")["id"]
    with pytest.raises(sealing.WrongPassphrase):
        await a.vault_rotate("wrong pass")
    await a.vault_rotate("long enough")
    a.cache.clear()
    assert a.manifest.shared("vault")["id"] != first and await read(a, "/s.bin") == BIG  # readable before resealing
    await b.pull()
    assert b.locked
    await b.vault_unlock("long enough")
    await b.exchange()
    b.cache.clear()
    assert await read(b, "/s.bin") == BIG
    await a.exchange()
    await a.reseal()
    assert not a._outdated() and {p["k"] for n in a.manifest.stored() for p in n.parts} == {a.manifest.shared("vault")["id"]}
    a.cache.clear()
    assert await read(a, "/s.bin") == BIG and await read(a, "/t.txt") == b"text"
    with pytest.raises(sealing.WrongPassphrase):
        await a.vault_recover(key, "another one")
    await a.vault_rotate("long enough")  # twice: the first key is still in the ring
    assert await read(a, "/s.bin") == BIG and len(a.manifest.shared("vault")["old"]) == 2


async def test_a_new_key_nobody_heard_of_is_taken_back(boat, monkeypatch):
    e = await boat()
    await e.vault_create("long enough")
    await put(e, "/s", b"s")
    await e.exchange()
    was, real, calls = e.manifest.shared("vault")["id"], e.carrier.put, []

    async def put_once(*a, **k):
        calls.append(1)
        raise OSError("no net")
    monkeypatch.setattr(e.carrier, "put", put_once)
    with pytest.raises(OSError):
        await e.vault_rotate("long enough")
    assert calls and not e.locked and e.manifest.shared("vault")["id"] == was
    monkeypatch.setattr(e.carrier, "put", real)
    assert await read(e, "/s") == b"s"


async def test_an_old_database_is_encrypted_and_nothing_is_lost(tmp_path):
    f = tmp_path / "manifest.db"
    m = Manifest(f, "dev")
    for i in range(50):
        m.put(f"/name-{i}", 1, [{"c": "hold", "m": i + 1, "n": 1, "o": 1}])
    m.set_local("x", 1)
    m.close()
    assert b"name-7" in f.read_bytes()
    key = "ab" * 32
    m = Manifest(f, "dev", key=key)
    assert len(m.files()) == 50 and m.local("x") == 1
    m.put("/later", 1, [])
    m.close()
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("manifest.db*"))
    assert b"name-7" not in raw and b"later" not in raw
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(f).execute("SELECT * FROM nodes")
    assert len(Manifest(f, "dev", key=key).files()) == 51


async def test_a_ruined_database_is_set_aside_and_read_again(boat):
    e = await boat()
    await put(e, "/x", b"x")
    await e.exchange()
    await e.stop()
    f = e.config.root / "manifest.db"
    f.write_bytes(R.randbytes(20_000))
    e = await boat()
    assert await read(e, "/x") == b"x" and list(e.config.root.glob("manifest.unreadable-*"))


async def test_nothing_readable_is_left_on_this_computer(boat):
    e = await boat()
    await e.configure({"read_cache_mb": 100})
    text = b"a very private sentence " * 100
    await put(e, "/private-name.txt", text)
    e.cache.clear()
    assert await read(e, "/private-name.txt") == text
    e.offline_files.pin(e.manifest.need("/private-name.txt"), True)
    await e.offline_files.tend()
    e.cache._mem.clear()
    assert await read(e, "/private-name.txt") == text
    await e.stop()
    for p in e.config.root.rglob("*"):
        if p.is_file() and p.name != "vaultmesh.log":
            raw = p.read_bytes()
            assert b"very private" not in raw and b"private-name" not in raw, p
    assert list((e.config.root / "cache").rglob("*.box"))


async def test_hours_for_background_transfers(boat, monkeypatch):
    e = await boat()
    assert e.in_hours()
    now = [""]
    monkeypatch.setattr(time, "strftime", lambda f, *a: now[0])
    e.config.update(hours_from="23:00", hours_to="06:30")
    for t, want in (("23:00", True), ("02:00", True), ("06:30", False), ("12:00", False)):
        now[0] = t
        assert e.in_hours() == want
    e.config.update(hours_from="09:00", hours_to="17:00")
    now[0] = "12:00"
    assert e.in_hours()
    now[0] = "18:00"
    assert not e.in_hours()
    await asyncio.sleep(0)
