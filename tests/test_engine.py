import asyncio
import random

import pytest
from conftest import read, stream, until

from vaultmesh import cargo
from vaultmesh.cargo import Locked
from vaultmesh.carrier import Gone
from vaultmesh.engine import Cancelled
from vaultmesh.manifest import NotFound, fixed_id

BIG = random.Random(1).randbytes(3_500_000)


async def put(e, path, data=b"hello", total=True):
    return await e.receive(path, stream(data), len(data) if total else None)


@pytest.mark.parametrize("sealed", [False, True])
@pytest.mark.parametrize("known", [False, True])
async def test_store_split_and_read_any_range(boat, monkeypatch, sealed, known):
    monkeypatch.setattr(cargo, "PART", 1_300_000)
    e = await boat()
    if sealed:
        await e.vault_create("long enough")
    n = await put(e, "/a/b/big.bin", BIG, known)
    assert len(n.parts) in (3, 4) and n.size == len(BIG)  # blocks are not divided between messages
    e.cache.clear()
    assert await read(e, "/a/b/big.bin") == BIG
    r = random.Random(2)
    for _ in range(25):
        a = r.randrange(len(BIG))
        b = r.randrange(a, len(BIG)) + 1
        assert await read(e, "/a/b/big.bin", a, b) == BIG[a:b]
    raw = b"".join(p.read_bytes() for p in (e.carrier.root / "hold").glob("*.bin"))
    names = "".join(p.read_text() for p in (e.carrier.root / "hold").glob("*.json"))
    assert (BIG[:1000] in raw) != sealed
    assert ("big.bin" in names) != sealed


async def test_empty_file_and_overwrite_and_trash(boat):
    e = await boat()
    await put(e, "/x.txt", b"")
    await put(e, "/x.txt", b"one")
    await put(e, "/x.txt", b"two")
    assert await read(e, "/x.txt") == b"two"
    (old,) = e.manifest.trash()
    e.manifest.restore(old.id)
    assert await read(e, "/x (2).txt") == b"one"
    e.manifest.remove("/x.txt")
    msg = e.manifest.trash()[0].parts[0]["m"]
    await e.sweep()
    assert await e.carrier.exists("hold", [msg])
    await e.empty_trash()
    assert not await e.carrier.exists("hold", [msg])
    assert await read(e, "/x (2).txt") == b"one"


async def test_interrupted_upload_is_not_listed(boat, monkeypatch):
    monkeypatch.setattr(cargo, "PART", 1_000_000)
    e = await boat()

    async def broken():
        yield BIG[:2_500_000]
        raise ConnectionResetError("gone")
    with pytest.raises(ConnectionResetError):
        await e.receive("/f", broken(), len(BIG))
    with pytest.raises(OSError):
        await e.receive("/f", stream(BIG[:100]), len(BIG))
    assert e.manifest.find("/f") is None
    assert len(list((e.carrier.root / "hold").glob("*.bin"))) == 2  # kept a day for the next try, see test_blocks.py
    assert [t.state for t in e.transfers.values()] == ["failed"]
    await put(e, "/f")
    assert not e.transfers


async def test_cancel_refuses_one_retry(boat):
    e = await boat()
    gate = asyncio.Event()

    async def slow():
        yield b"x" * 1000
        await gate.wait()
    job = asyncio.create_task(e.receive("/slow", slow(), 5000))
    await until(lambda: e.transfers)
    e.cancel(next(iter(e.transfers)))
    with pytest.raises(Cancelled):
        await job
    with pytest.raises(Cancelled):
        await put(e, "/slow")
    await put(e, "/slow")


# ---------------------------------------------------------------- several computers

async def test_two_computers_share_a_drive(boat):
    a, b = await boat("a"), await boat("b")
    await put(a, "/docs/one", b"1")
    await a.exchange()
    await put(b, "/docs/two", b"2")
    await b.exchange()
    await a.exchange()
    for e in (a, b):
        assert await read(e, "/docs/one") == b"1"
        assert await read(e, "/docs/two") == b"2"
        assert len(e.manifest.children("root")) == 1
    a.manifest.remove("/docs/one")
    await a.exchange()
    await b.pull()
    with pytest.raises(NotFound):
        b.manifest.need("/docs/one")
    assert len(await a.carrier.snapshots(0)) == 1


async def test_simultaneous_publish_loses_nothing(boat):
    a, b = await boat("a"), await boat("b")
    await put(a, "/a", b"a")
    await put(b, "/b", b"b")
    await asyncio.gather(a.exchange(), b.exchange())
    for _ in range(3):
        await a.exchange()
        await b.exchange()
    assert {n.name for n in a.manifest.files()} == {n.name for n in b.manifest.files()} == {"a", "b"}
    assert len(await a.carrier.snapshots(0)) == 1


async def test_new_computer_needs_the_passphrase(boat):
    a = await boat("a")
    await put(a, "/open", b"o")
    await a.vault_create("long enough")
    await put(a, "/secret", b"s")
    await a.exchange()
    b = await boat("b")
    assert b.locked and b.has_vault and not b.manifest.files()
    with pytest.raises(Locked):
        await put(b, "/nope")
    with pytest.raises(ValueError):
        await b.vault_create("another one")
    await b.exchange()  # must not publish an empty list over the real one
    with pytest.raises(Exception, match="does not open"):
        await b.vault_unlock("wrong pass")
    await b.vault_unlock("long enough")
    await until(lambda: b.manifest.find("/secret"))
    assert await read(b, "/secret") == b"s" and await read(b, "/open") == b"o"
    await b.vault_change("long enough", "brand new one")
    await b.exchange()
    await a.exchange()
    assert not a.locked and await read(a, "/secret") == b"s"


async def test_unreadable_snapshot_is_never_overwritten(boat):
    a = await boat("a")
    await a.carrier.put("hold", "manifest.stow", "#stow", None, stream(b"from the future"))
    await put(a, "/x")
    with pytest.raises(ValueError):
        await a.exchange()
    assert a.sync_error and len(await a.carrier.snapshots(0)) == 1


# ---------------------------------------------------------------- channels and imports

async def test_folder_channels(boat):
    e = await boat()
    await put(e, "/early.txt", b"early")
    e.config.update(folder_channels=True)
    await asyncio.gather(put(e, "/Trips/a", b"a"), put(e, "/Trips/b", b"b"))
    chans = [c for c in await e.carrier.chats() if c.chat != "me"]
    assert [c.title for c in chans] == ["Trips"]
    chat = chans[0].chat
    # moved in: forwarded without a new upload
    e.manifest.move("/early.txt", "/Trips/early.txt")
    await e.harbor.tend_folders()
    assert e.manifest.need("/Trips/early.txt").parts[0]["c"] == chat
    assert await read(e, "/Trips/early.txt") == b"early"
    # sent from a phone
    await e.carrier.put(chat, "photo.jpg", "", None, stream(b"jpg"))
    await e.harbor.tend_folders()
    assert await read(e, "/Trips/photo.jpg") == b"jpg"
    # renamed on either side
    e.manifest.move("/Trips", "/Travel")
    await e.harbor.tend_folders()
    assert (await e.carrier.chats())[0].title == "Travel"
    await e.carrier.rename(chat, "Journeys")
    await e.harbor.tend_folders()
    assert e.manifest.find("/Journeys/a")
    # the phone's message is not ours to delete
    ids = {p["m"] for n in e.manifest.files() for p in n.parts}
    e.manifest.remove("/Journeys")
    await e.empty_trash()
    assert len(await e.carrier.exists(chat, list(ids))) == 1


async def test_channel_names_are_hidden_with_a_vault(boat):
    e = await boat()
    await e.vault_create("long enough")
    e.config.update(folder_channels=True)
    await put(e, "/Private/a")
    assert all("Private" not in c.title for c in await e.carrier.chats())


async def test_import_is_idempotent_across_computers(boat):
    a, b = await boat("a"), await boat("b")
    await a.carrier.put("me", "song.mp3", "", None, stream(b"la"))
    await a.carrier.put("me", "song.mp3", "", None, stream(b"la la"))
    a.manifest.share("import:me", {"title": "Saved Messages"})
    await a.exchange()
    await b.pull()
    assert await a.harbor.run_imports() == await b.harbor.run_imports() == 2
    await a.exchange()
    await b.exchange()
    await a.exchange()
    for e in (a, b):
        assert sorted(e.manifest.path_of(n) for n in e.manifest.files()) == [
            "/Telegram/Saved Messages/Music/song (2).mp3", "/Telegram/Saved Messages/Music/song.mp3"]
    a.manifest.remove("/Telegram/Saved Messages/Music/song.mp3")
    a.manifest.set_local("cursor:me", 0)
    assert await a.harbor.run_imports() == 0  # deleted on the drive stays deleted
    await a.empty_trash()
    assert len(await a.carrier.exists("me", [1, 2])) == 2  # and the original is untouched
    assert a.manifest.by_id(fixed_id("me:1"))


async def test_deleted_on_telegram(boat):
    e = await boat()
    for i in range(30):
        await put(e, f"/f{i}", bytes([i]))
    first = e.manifest.need("/f0").parts[0]["m"]
    await e.carrier.delete("hold", [first])
    assert await e.harbor.notice_deletions() == ["/f0"]
    await e.carrier.delete("hold", [n.parts[0]["m"] for n in e.manifest.files()][:20])
    assert await e.harbor.notice_deletions() == []  # suspicious: touch nothing
    assert len(e.manifest.files()) == 29
    e.cache.clear()
    alive = await e.carrier.exists("hold", [n.parts[0]["m"] for n in e.manifest.files()])
    lost = next(n for n in e.manifest.files() if n.parts[0]["m"] not in alive)
    with pytest.raises(Gone):
        await read(e, e.manifest.path_of(lost))


async def test_restart_keeps_everything(boat):
    a = await boat("same")
    await put(a, "/k", b"k")
    await a.stop()
    b = await boat("same")
    assert await read(b, "/k") == b"k"
    assert b.config["device"] == a.config["device"]


async def test_import_schedule(boat):
    from datetime import datetime
    e = await boat()
    e.manifest.set_local("imported_at", datetime(2026, 5, 1, 10, 0).timestamp())
    await e.configure({"import_mode": "daily", "import_time": "03:00"})
    assert datetime.fromtimestamp(e.next_import()) == datetime(2026, 5, 2, 3, 0)
    await e.configure({"import_mode": "interval", "import_minutes": 1})
    assert e.next_import() == datetime(2026, 5, 1, 10, 5).timestamp()
    with pytest.raises(ValueError):
        await e.configure({"letter": "C"})
