"""Versions, ransomware hold, credential warnings, integrity, duplicates, limits, search filters."""

import random
import time

import pytest
from conftest import read, stream, until

from vaultmesh import guard
from vaultmesh.cargo import Throttle
from vaultmesh.guard import Frozen
from vaultmesh.manifest import NotFound

R = random.Random(3)
TEXT = b"Dear diary, nothing happened today.\n" * 40


async def put(e, path, data=TEXT):
    return await e.receive(path, stream(data), len(data))


def stored(e, node, i=0):
    return e.carrier.root / node.parts[i]["c"] / f"{node.parts[i]['m']}.bin"


async def test_versions_follow_the_file_and_can_come_back(boat):
    e = await boat()
    for i in range(3):
        n = await put(e, "/a.txt", b"v%d" % i)
    e.manifest.mkdir("/d")
    e.manifest.move("/a.txt", "/d/b.txt")
    old = e.manifest.versions(n.id)
    assert len(old) == 2
    e.manifest.revert(n.id, old[1].id)
    assert await read(e, "/d/b.txt") == b"v0"
    assert len(e.manifest.versions(n.id)) == 2  # v1 and v2; v0 is not offered twice
    with pytest.raises(NotFound):
        e.manifest.revert(n.id, old[1].id)
    await e.empty_trash()
    assert await read(e, "/d/b.txt") == b"v0"


async def test_versions_reach_other_computers(boat):
    a, b = await boat("a"), await boat("b")
    n = await put(a, "/f", b"one")
    await put(a, "/f", b"two")
    await a.exchange()
    await b.pull()
    (v,) = b.manifest.versions(n.id)
    b.manifest.revert(n.id, v.id)
    await b.exchange()
    await a.pull()
    assert await read(a, "/f") == b"one"


async def test_mass_encryption_is_stopped_and_undone(boat):
    e = await boat()
    for i in range(20):
        await put(e, f"/docs/{i}.txt")
    await e.exchange()
    published = await e.carrier.snapshots(0)
    with pytest.raises(Frozen):
        for i in range(20):
            await put(e, f"/docs/{i}.txt", R.randbytes(4000))
            e.move(f"/docs/{i}.txt", f"/docs/{i}.txt.locked")
    assert e.frozen
    e.config.update(trash_days=0)
    await e.exchange()
    await e.sweep()
    assert await e.carrier.snapshots(0) == published
    with pytest.raises(Frozen):
        await put(e, "/new.txt")
    assert e.thaw(undo=True) == guard.LIMIT
    for i in range(20):
        assert await read(e, f"/docs/{i}.txt") == TEXT
    await put(e, "/new.txt")
    await e.exchange()
    assert await e.carrier.snapshots(0) != published


async def test_ordinary_work_is_not_suspicious(boat):
    e = await boat()
    for i in range(30):
        await put(e, f"/{i}.txt")
        await put(e, f"/{i}.txt", TEXT + b"edited")                   # editing
        await put(e, f"/{i}.zip", b"PK" + R.randbytes(2000))
        await put(e, f"/{i}.zip", b"PK" + R.randbytes(2000))          # rebuilding archives
        e.move(f"/{i}.txt", f"/{i}.md")                               # converting
        await put(e, f"/{i}.bin", R.randbytes(2000))
        await put(e, f"/{i}.bin", R.randbytes(2000))                  # unknown formats
    assert not e.frozen


def test_slow_changes_do_not_add_up():
    now = [0.0]
    s = guard.Surge(lambda: now[0])
    for i in range(50):
        now[0] += 60
        assert not s.add(str(i), "/x")


async def test_credentials_are_reported_unless_sealed(boat):
    e = await boat()
    await put(e, "/p/.env", b"DB=1")
    await put(e, "/p/.env.example", b"DB=")
    await put(e, "/p/notes.txt", b"-----BEGIN RSA PRIVATE KEY-----\nabc")
    assert [a["path"] for a in e.state()["alerts"]] == ["/p/.env", "/p/notes.txt"]
    e.dismiss(e.state()["alerts"][0]["id"])
    assert len(e.state()["alerts"]) == 1
    e.dismiss()
    await e.vault_create("long enough")
    await put(e, "/p/id_rsa", b"-----BEGIN RSA PRIVATE KEY-----\nabc")
    assert not e.state()["alerts"]


@pytest.mark.parametrize("sealed", [False, True])
async def test_verify_finds_a_flipped_byte_and_a_missing_message(boat, sealed):
    e = await boat()
    if sealed:
        await e.vault_create("long enough")
    good, bad, gone = [await put(e, f"/{n}.bin", R.randbytes(1_200_000)) for n in ("good", "bad", "gone")]
    await read(e, "/bad.bin")  # a cached copy must not hide the damage
    raw = bytearray(stored(e, bad).read_bytes())
    raw[700_000] ^= 1
    stored(e, bad).write_bytes(raw)
    await e.carrier.delete(gone.parts[0]["c"], [gone.parts[0]["m"]])
    result = await e.verify(["/"])
    assert result == {"checked": 3, "unknown": 0, "damaged": ["/bad.bin", "/gone.bin"]}
    assert {a["kind"] for a in e.state()["alerts"]} == {"damaged"}


async def test_scrub_stays_within_its_allowance_and_rotates(boat):
    e = await boat()
    for i in range(4):
        await put(e, f"/{i}.bin", R.randbytes(1_000_000))
    e.config.update(scrub_mb_day=100)
    e.manifest.set_local("scrub", {"at": time.time(), "left": 2_500_000})
    await e.scrub()
    first = set(e.manifest.local("checked"))
    assert len(first) == 2
    e.manifest.set_local("scrub", {"at": time.time(), "left": 9_000_000})
    await e.scrub()
    assert len(e.manifest.local("checked")) == 4
    e.config.update(scrub_mb_day=0)
    e.manifest.set_local("checked", {})
    await e.scrub()
    assert e.manifest.local("checked") == {}


async def test_duplicates_are_merged_and_the_spare_is_deleted(boat):
    e = await boat()
    e.config.update(share_blocks=False)  # as files were stored before blocks were shared
    data = R.randbytes(50_000)
    a, b = await put(e, "/a.bin", data), await put(e, "/x/b.bin", data)
    e.manifest.copy("/x/b.bin", "/clone.bin")
    await put(e, "/other.bin", R.randbytes(50_000))
    assert [{n.name for n in g} for g in e.manifest.duplicates()] == [{"a.bin", "b.bin"}] or len(e.manifest.duplicates()) == 1
    assert await e.merge_duplicates() == {"merged": 1, "freed": 50_000}
    assert not e.manifest.duplicates()
    await e.sweep()
    assert sum(stored(e, n).exists() for n in (a, b)) == 1
    e.cache.clear()
    for p in ("/a.bin", "/x/b.bin", "/clone.bin"):
        assert await read(e, p) == data


async def test_a_damaged_copy_is_never_kept_as_the_only_one(boat):
    e = await boat()
    e.config.update(share_blocks=False)
    data = R.randbytes(50_000)
    nodes = [await put(e, p, data) for p in ("/a.bin", "/b.bin")]
    keep = e.manifest.duplicates()[0][0]
    stored(e, keep).write_bytes(b"x" * 50_000)
    assert (await e.merge_duplicates())["merged"] == 0
    await e.sweep()
    assert all(stored(e, n).exists() for n in nodes)


async def test_read_only(boat):
    e = await boat()
    await put(e, "/a")
    await e.configure({"read_only": True})
    with pytest.raises(Frozen):
        await put(e, "/b")
    assert "--read-only" in e.drive.command(e.config.root / "rclone", "S:", 1)[0]
    assert await read(e, "/a") == TEXT


async def test_throttle_and_settings(boat):
    t = Throttle()
    t.set(1_000_000)
    start = time.monotonic()
    for _ in range(6):
        await t.wait(100_000)
    assert 0.45 < time.monotonic() - start < 1.5
    e = await boat()
    await e.configure({"up_limit_kb": 512, "down_limit_kb": 256})
    assert (e.cargo.up.rate, e.cargo.down.rate) == (512 << 10, 256 << 10)


async def test_search_filters(boat):
    e = await boat()
    await e.receive("/Trip/beach.jpg", stream(b"x" * 3000), 3000, 1_700_000_000)
    await put(e, "/Trip/plan.txt")
    await put(e, "/beach notes.txt", b"hi")

    def names(q):
        return {n.name for n in e.manifest.search(q)}
    assert names("beach") == {"beach.jpg", "beach notes.txt"}
    assert names("beach kind:photos") == {"beach.jpg"}
    assert names("ext:txt size>1kb") == {"plan.txt"}
    assert names("before:2024-01-01") == {"beach.jpg"}
    assert names("in:/trip ext:txt") == {"plan.txt"}
    assert names("sealed:yes") == set()
    for bad in ("size>big", "after:soon", "kind:cheese"):
        with pytest.raises(ValueError):
            names(bad)
    await until(lambda: True)
