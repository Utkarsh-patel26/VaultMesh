"""Several storages: copies, pieces, failing ones, moving, repair, and coming back without the account."""

import os
import random

import pytest
from conftest import read, stream

from vaultmesh.fleet import Fleet
from vaultmesh.manifest import ref


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


async def join(e, tmp_path, *names):
    e._gather(force=True)
    return [await e.fleet.add("folder", {"path": str(tmp_path / n)}, n) for n in names]


def noise(n, seed=1):
    return random.Random(seed).randbytes(n)


def blobs(folder):
    return [f for f in (folder / "blobs").iterdir() if f.suffix != ".json"]


async def test_nothing_changes_with_one_storage(boat):
    e = await boat()
    assert e.fleet is None and e.state()["stores"] is None


async def test_one_drive_over_two_storages(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    e.manifest.mkdir("/Films")
    e.fleet.set_place("/Films", x)
    a, b = noise(1_500_000), noise(400_000, 2)
    await put(e, "/Films/sub/a.bin", a)
    await put(e, "/b.bin", b)
    assert {p["c"] for p in e.manifest.need("/Films/sub/a.bin").parts} == {f"{x}:hold"}
    assert {p["c"] for p in e.manifest.need("/b.bin").parts} == {"hold"}
    assert await read(e, "/Films/sub/a.bin") == a and await read(e, "/b.bin") == b
    assert await read(e, "/Films/sub/a.bin", 700_000, 900_001) == a[700_000:900_001]
    with pytest.raises(ValueError):
        await e.fleet.drop(x)
    other = await boat("two")  # a computer without that disk lists the file and says why it does not open
    await e.exchange()
    await other.pull()
    assert other.fleet and other.manifest.find("/Films/sub/a.bin")
    with pytest.raises(OSError, match="not connected"):
        await read(other, "/Films/sub/a.bin")
    await other.harbor.notice_deletions()
    assert other.manifest.find("/Films/sub/a.bin")
    e.manifest.remove("/Films/sub/a.bin")
    e.config.update(trash_days=0)
    await e.empty_trash()
    e.manifest.set_local("discard", [[c, m, 0] for c, m, _ in e.manifest.local("discard")])
    await e.sweep()
    assert len(blobs(tmp_path / "disk")) == 1  # only its badge


@pytest.mark.parametrize("sealed", [False, True])
async def test_copies_are_read_and_repair(boat, tmp_path, sealed):
    e = await boat()
    if sealed:
        await e.vault_create("a long passphrase")
        e.vault_seal(True)
    x, = await join(e, tmp_path, "disk")
    e.fleet.set_policy("copy", [x])
    data = noise(2_300_000)
    n = await put(e, "/a.bin", data)
    await e.fleet.tend()
    assert not e.fleet.lacking()
    old = ref(n.parts[0])
    await e.fleet.main.delete(*[old[0], [old[1]]])
    e.cache.clear()
    assert await read(e, "/a.bin") == data                      # from the copy
    assert await e.harbor.notice_deletions() == []              # stored again instead of dropped
    n = e.manifest.need("/a.bin")
    assert n.parts[0]["c"] == "hold" and ref(n.parts[0]) != old
    assert await e.fleet.main.exists("hold", [n.parts[0]["m"]])
    for f in blobs(tmp_path / "disk"):
        f.write_bytes(b"")
    e.cache.clear()
    assert await read(e, "/a.bin") == data


async def test_damaged_original_is_stored_again(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    e.fleet.set_policy("copy", [x])
    data = noise(900_000)
    n = await put(e, "/a.bin", data)
    await e.fleet.tend()
    m = n.parts[0]["m"]
    real = e.fleet.main.block

    async def rotten(chat, msg, index):
        out = await real(chat, msg, index)
        return b"\0" * len(out) if (chat, msg) == ("hold", m) else out
    e.fleet.main.block = rotten
    e.cache.clear()
    assert (await e.verify(["/a.bin"]))["damaged"] == []
    assert e.manifest.need("/a.bin").parts[0]["m"] != m
    e.cache.clear()
    assert await read(e, "/a.bin") == data


@pytest.mark.parametrize("size", [1, 5000, 524_288, 1_048_576, 1_048_577, 3_700_001])
async def test_pieces_survive_a_lost_storage(boat, tmp_path, size):
    e = await boat()
    ids = await join(e, tmp_path, "disk-one", "disk-two", "disk-three", "disk-four")
    e.fleet.set_policy("shards", ids, 2)
    data = noise(size)
    n = await put(e, "/a.bin", data)
    await e.fleet.tend()
    entry = e.manifest.shared(f"copy:hold/{n.parts[0]['m']}")
    assert entry["rs"]["k"] == 2 and len(entry["rs"]["at"]) == 4
    used = sum(f.stat().st_size for d in ("disk-one", "disk-two", "disk-three", "disk-four") for f in blobs(tmp_path / d))
    assert used < 2 * size + 4 * 524_288 + 20 or size > 524_288
    await e.fleet.main.delete("hold", [n.parts[0]["m"]])
    for d in ("disk-one", "disk-three"):  # any two of the four
        for f in blobs(tmp_path / d):
            f.unlink()
    e.cache.clear()
    assert await read(e, "/a.bin") == data
    assert await read(e, "/a.bin", size // 3, size) == data[size // 3:]
    assert (await e.fleet.heal_all()) == {"fixed": 1, "lost": 0}
    for d in ("disk-two", "disk-four"):
        for f in blobs(tmp_path / d):
            f.unlink()
    e.cache.clear()
    assert await read(e, "/a.bin") == data


async def test_moving_to_another_storage(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    files = {f"/f{i}.bin": noise(300_000 + i, i) for i in range(5)}
    for p, d in files.items():
        await put(e, p, d)
    e.history.save(label="before")
    e.fleet.migrate("main", x)
    await e.fleet.tend()
    assert e.manifest.local("migrate") is None
    assert all(p["c"] == f"{x}:hold" for f in files for p in e.manifest.need(f).parts)
    await e.sweep()
    left = [f async for f in e.fleet.main.media("hold", 0) if f.name != "manifest.stow"]
    assert not left
    e.cache.clear()
    for p, d in files.items():
        assert await read(e, p) == d
    e.manifest.remove("/f1.bin")
    out = await e.history.restore(next(r["name"] for r in e.history.rows() if r["label"]))  # an older list finds them too
    assert out["missing"] == []
    assert await read(e, "/f1.bin") == files["/f1.bin"]


async def test_a_move_with_a_bad_copy_deletes_nothing(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    n = await put(e, "/a.bin", noise(300_000))
    carrier = e.fleet.stores[x].carrier
    real = carrier.block

    async def rotten(chat, msg, index):
        return bytes(len(await real(chat, msg, index)))
    carrier.block = rotten
    e.fleet.migrate("main", x)
    with pytest.raises(OSError, match="different"):
        await e.fleet.tend()
    assert e.manifest.need("/a.bin").parts == n.parts
    await e.sweep()
    assert await e.fleet.main.exists("hold", [n.parts[0]["m"]])


async def test_a_storage_that_fails_is_left_out(boat, tmp_path):
    e = await boat()
    x, y = await join(e, tmp_path, "bad", "good")
    e.fleet.set_place("", x)

    async def broken(*a, **k):
        raise ConnectionError("unplugged")
    e.fleet.stores[x].carrier.put = broken
    with pytest.raises(OSError):
        await put(e, "/a.bin", b"1234")
    n = await put(e, "/a.bin", b"1234")
    assert n.parts[0]["c"] == "hold" and not e.offline
    e.offline = True  # Telegram is out of reach: another storage still takes files
    n = await put(e, "/b.bin", b"5678")
    assert n.parts[0]["c"] == f"{y}:hold"
    e.cache.clear()
    assert await read(e, "/b.bin") == b"5678"
    e.fleet.set_place("", "fast")
    e.offline = False
    e.fleet.stores[y].rate["up"] = 9e9
    e.fleet.stores["main"].rate["up"] = 1.0
    assert e.fleet.place("/c") == f"{y}:hold"


async def test_another_disk_at_the_same_place_is_refused(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    e.fleet.set_place("", x)
    await put(e, "/a.bin", noise(5000))
    await e.stop()
    (tmp_path / "disk").rename(tmp_path / "away")
    e = await boat()
    await e.fleet.connect()
    assert not e.fleet.stores[x].up and "Something else" in e.fleet.stores[x].error
    await e.harbor.notice_deletions()
    assert e.manifest.find("/a.bin")


async def test_copies_go_with_the_file(boat, tmp_path):
    e = await boat()
    ids = await join(e, tmp_path, "disk-one", "disk-two", "disk-three")
    e.fleet.set_policy("copy", ids[:1])
    await put(e, "/a.bin", noise(300_000))
    await e.fleet.tend()
    e.fleet.set_policy("shards", ids, 1)
    await e.fleet.tend()
    assert len(blobs(tmp_path / "disk-one")) >= 3
    e.manifest.remove("/a.bin")
    await e.fleet.tend()
    assert e.manifest.shared_prefix("copy:")  # still in the trash
    await e.empty_trash()
    e.fleet.tidy()
    e.manifest.set_local("discard", [[c, m, 0] for c, m, _ in e.manifest.local("discard")])
    await e.sweep()
    assert not e.manifest.shared_prefix("copy:")
    for d in ("disk-one", "disk-two", "disk-three"):
        left = [f for f in blobs(tmp_path / d) if f.stat().st_size >= 100_000]
        assert not left


async def test_rot_in_a_copy_is_noticed(boat, tmp_path):
    e = await boat()
    x, = await join(e, tmp_path, "disk")
    e.fleet.set_policy("copy", [x])
    e.config.update(scrub_mb_day=100)
    await put(e, "/a.bin", noise(300_000))
    await e.fleet._protect()
    big = next(f for f in blobs(tmp_path / "disk") if f.stat().st_size == 300_000)
    raw = bytearray(big.read_bytes())
    raw[1000] ^= 1
    big.write_bytes(raw)
    await e.fleet._audit()
    assert e.fleet.lacking()
    await e.fleet._protect()
    (entry,) = e.manifest.shared_prefix("copy:").values()
    assert await e.fleet._sound(tuple(entry["to"][0]), entry)


@pytest.mark.parametrize("mode", ["copy", "shards"])
@pytest.mark.parametrize("sealed", [False, True])
async def test_back_without_the_account(boat, tmp_path, monkeypatch, mode, sealed):
    e = await boat()
    e.config.update(account=1)
    if sealed:
        await e.vault_create("a long passphrase")
        e.vault_seal(True)
    data = {"/Docs/a.bin": noise(700_000), "/b.txt": b"hello"}
    ids = await join(e, tmp_path, "disk-one", "disk-two", "disk-three")
    for p, d in data.items():
        await put(e, p, d)
    e.fleet.set_policy(mode, ids if mode == "shards" else ids[:1], 1)
    await e.fleet.tend()
    await put(e, "/late.txt", b"never copied")
    e.fleet._saved = (-1, 0)
    monkeypatch.setattr(Fleet, "_protect", lambda self: __import__("asyncio").sleep(0))
    await e.fleet.tend()
    await e.stop()
    (tmp_path / "telegram").rename(tmp_path / "banned")  # the account is gone with everything in it
    new = await boat("new")
    new.config.update(account=2)
    await put(new, "/mine.txt", b"x" * 10)  # messages of the new account have the same numbers
    await join(new, tmp_path, "disk-one", "disk-two", "disk-three")
    assert set(new.fleet.stores) == {"main", *ids}
    if sealed:
        with pytest.raises(ValueError):
            await new.fleet.recover(ids[0])
    out = await new.fleet.recover(ids[0], "a long passphrase" if sealed else "")
    assert out["files"] == 2 and out["lost"] == ["late.txt"]
    for p, d in data.items():
        assert await read(new, p) == d
    assert await read(new, "/mine.txt") == b"x" * 10
    await new.exchange()


async def test_same_bytes_in_random_trouble(boat, tmp_path):
    """Whatever single storage is lost at any time, every file stays readable."""
    e = await boat()
    ids = await join(e, tmp_path, "disk-one", "disk-two", "disk-three")
    e.fleet.set_policy("shards", ids, 1)
    rng, files = random.Random(7), {}
    for step in range(12):
        path, data = f"/{rng.randrange(6)}.bin", rng.randbytes(rng.choice([10, 70_000, 600_000]))
        await put(e, path, data)
        files[path] = data
        await e.fleet.tend()
        if step % 4 == 3:
            hit = rng.choice(["disk-one", "disk-two", "disk-three", None])
            if hit:
                for f in blobs(tmp_path / hit):
                    if f.stat().st_size > 5000 or f.stat().st_size == 5:
                        os.unlink(f)
            else:
                await e.fleet.main.delete("hold", [ref(p)[1] for n in e.manifest.files() for p in n.parts])
            e.cache.clear()
            for p, d in files.items():
                assert await read(e, p) == d
            await e.fleet.heal_all()
            e.manifest.set_local("copies_seen", 0)
            await e.fleet.tend()
            await e.fleet.tend()
            assert not e.fleet.lacking()
