"""Folders kept the same in both directions, also under random histories, crashes and changes in between."""

import os
import random
import time

import pytest
from conftest import read, stream

from vaultmesh import sync
from vaultmesh.sync import ASIDE


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(sync, "SETTLE", 0)


def write(top, path, data, back=0.0):
    f = top / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    t = time.time() - 100 + back
    os.utime(f, (t, t))


def local(top):
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file() and ASIDE not in p.parts}


async def drive(e, home="/Work"):
    return {e.manifest.path_of(n)[len(home) + 1:]: await read(e, e.manifest.path_of(n)) for n in e.manifest.subtree(e.manifest.need(home)) if not n.is_dir}


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


async def stored(e):
    """Every content the drive still has, earlier versions and trash included."""
    return {b"".join([c async for c in e.read(n, 0, n.size)]) for n in e.manifest.stored()}


async def both(e, tmp_path, **more):
    top = tmp_path / "work"
    top.mkdir(exist_ok=True)
    return top, e.syncs.add(str(top), "/Work", **more)["id"]


async def test_both_ways(boat, tmp_path):
    e = await boat()
    top, i = await both(e, tmp_path)
    write(top, "a/one.txt", b"1")
    await put(e, "/Work/b/two.txt", b"2")
    await e.syncs.run(i)
    assert local(top) == await drive(e) == {"a/one.txt": b"1", "b/two.txt": b"2"}
    stamps = {n.id: n.stamp for n in e.manifest.files()}
    await e.syncs.run(i)
    assert stamps == {n.id: n.stamp for n in e.manifest.files()}  # nothing to do means nothing done
    write(top, "a/one.txt", b"1 changed", 5)
    await put(e, "/Work/b/two.txt", b"2 changed")
    os.rename(top / "a", top / "c")
    await e.syncs.run(i)
    assert local(top) == await drive(e) == {"c/one.txt": b"1 changed", "b/two.txt": b"2 changed"}
    os.unlink(top / "c" / "one.txt")
    await e.syncs.run(i)
    assert await drive(e) == {"b/two.txt": b"2 changed"}
    assert any(n.name == "one.txt" for n in e.manifest.trash())
    e.manifest.remove("/Work/b/two.txt")
    await e.syncs.run(i)
    assert local(top) == {} and [p.read_bytes() for p in (top / ASIDE).rglob("two*") if p.is_file() and p.read_bytes() == b"2 changed"]
    assert not (top / "b").exists()


async def test_first_time_with_equal_files_moves_nothing(boat, tmp_path):
    e = await boat()
    data = random.Random(3).randbytes(3_000_000)
    n = await put(e, "/Work/big.bin", data)
    top, i = await both(e, tmp_path)
    write(top, "big.bin", data)
    write(top, "BIG2.bin", b"x")
    got = []
    real = e.read
    e.read = lambda *a: got.append(a) or real(*a)
    await e.syncs.run(i)
    assert e.manifest.need("/Work/big.bin").stamp == n.stamp and not e.syncs.conflicts and len(local(top)) == 2


async def test_conflict_keeps_both_and_is_settled(boat, tmp_path):
    e = await boat()
    top, i = await both(e, tmp_path)
    for keep, want in (("mine", b"here"), ("drive", b"there"), ("both", None)):
        write(top, "plan.txt", b"first " + keep.encode())
        await e.syncs.run(i)
        write(top, "plan.txt", b"here", 9)
        await put(e, "/Work/plan.txt", b"there")
        await e.syncs.run(i)
        both_ = {"plan.txt": b"here", "plan (from the drive).txt": b"there"}
        assert local(top) == await drive(e) == both_
        (row,) = e.syncs.view()["conflicts"]
        assert row["mine"]["size"] == 4 and row["drive"]["size"] == 5
        await e.syncs.settle(row["id"], keep)
        await e.syncs.run(i)
        assert not e.syncs.conflicts
        assert local(top) == await drive(e) == ({"plan.txt": want} if want else both_)
        if want:
            await e.syncs.run(i)


async def test_deleted_here_changed_there_stays(boat, tmp_path):
    e = await boat()
    top, i = await both(e, tmp_path)
    for n in ("a", "b", "c"):
        write(top, n, b"old " + n.encode())
    await e.syncs.run(i)
    os.unlink(top / "a")
    await put(e, "/Work/a", b"new a")
    e.manifest.remove("/Work/b")
    write(top, "b", b"new b", 4)
    await e.syncs.run(i)
    assert local(top) == await drive(e) == {"a": b"new a", "b": b"new b", "c": b"old c"}


async def test_an_empty_side_stops_everything(boat, tmp_path):
    e = await boat()
    top, i = await both(e, tmp_path)
    for n in range(12):
        write(top, f"{n}.txt", str(n).encode())
    await e.syncs.run(i)
    top.rename(tmp_path / "gone")
    out = await e.syncs.run(i)
    assert "not there" in out["problem"] and len(await drive(e)) == 12
    top.mkdir()
    out = await e.syncs.run(i)
    assert out["stopped"] and "12 of 12" in out["problem"] and len(await drive(e)) == 12
    await e.syncs.run(i, sure=True)
    assert await drive(e) == {}
    write(top, "last.txt", b"1")
    await e.syncs.run(i)
    os.unlink(top / "last.txt")
    assert not (await e.syncs.run(i))["problem"] and await drive(e) == {}  # one single file may be deleted


async def test_unreadable_and_busy_are_not_deleted(boat, tmp_path, monkeypatch):
    e = await boat()
    top, i = await both(e, tmp_path)
    for n in ("a/x", "a/y", "b"):
        write(top, n, n.encode())
    await e.syncs.run(i)
    real = os.scandir

    def denied(p):
        if str(p).endswith("a"):
            raise PermissionError(13, "denied", str(p))
        return real(p)
    monkeypatch.setattr(os, "scandir", denied)
    assert (await e.syncs.run(i))["problem"]
    monkeypatch.setattr(os, "scandir", real)
    assert len(await drive(e)) == 3
    write(top, "b", b"changed", 7)
    hashed = sync._hash
    monkeypatch.setattr(sync, "_hash", lambda p: hashed(p) if p.name != "b" else (_ for _ in ()).throw(PermissionError(13, "in use")))
    assert "in use" in (await e.syncs.run(i))["problem"]
    assert (await drive(e))["b"] == b"b"
    monkeypatch.setattr(sync, "_hash", hashed)
    await e.syncs.run(i)
    assert (await drive(e))["b"] == b"changed"


async def test_chosen_folders_only(boat, tmp_path):
    e = await boat()
    for n in ("Photos/a", "Films/b", "c"):
        await put(e, f"/Work/{n}", n.encode())
    top, i = await both(e, tmp_path, folders=["Photos"])
    await e.syncs.run(i)
    assert set(local(top)) == {"Photos/a"}
    e.syncs.choose(i, ["Photos", "Films"])
    await e.syncs.run(i)
    assert set(local(top)) == {"Photos/a", "Films/b"}
    e.syncs.choose(i, ["Photos"])
    os.unlink(top / "Films" / "b")  # making room here
    await e.syncs.run(i)
    e.syncs.choose(i, None)
    await e.syncs.run(i)
    assert set(local(top)) == set(await drive(e)) == {"Photos/a", "Films/b", "c"}


async def test_a_change_during_the_round_survives(boat, tmp_path):
    e = await boat()
    top, i = await both(e, tmp_path)
    write(top, "a", b"old")
    await e.syncs.run(i)
    await put(e, "/Work/a", b"from the drive")
    real = e.read

    async def slow(node, start, end):
        async for c in real(node, start, end):
            write(top, "a", b"typed just now", 50)
            yield c
    e.read = slow
    assert "just now" in (await e.syncs.run(i))["problem"]
    assert local(top)["a"] == b"typed just now"
    e.read = real
    await e.syncs.run(i)
    assert sorted(local(top).values()) == sorted((await drive(e)).values()) == [b"from the drive", b"typed just now"]


async def test_ignored_names_are_left_alone_on_both_sides(boat, tmp_path):
    e = await boat()
    await put(e, "/Work/x.tmp", b"drive only")
    top, i = await both(e, tmp_path)
    write(top, "node_modules/y", b"here only")
    for _ in range(3):
        await e.syncs.run(i)
    assert set(await drive(e)) == {"x.tmp"} and set(local(top)) == {"node_modules/y"}


async def test_places_that_make_no_sense(boat, tmp_path):
    e = await boat()
    top, _ = await both(e, tmp_path)
    (top / "in").mkdir()
    for folder, to in ((top / "in", "/Else"), (tmp_path, "/Else"), (top, "/Else"), (tmp_path / "none", "/Else")):
        with pytest.raises(ValueError):
            e.syncs.add(str(folder), to)
    (tmp_path / "ok").mkdir()
    for to in ("/", "/Work", "/work/deep"):
        with pytest.raises(ValueError):
            e.syncs.add(str(tmp_path / "ok"), to)


@pytest.mark.parametrize("seed", range(6))
async def test_random_histories_lose_nothing(boat, tmp_path, seed):
    """After every round both sides are equal, and every content ever written is still somewhere: in place, in the trash or set aside."""
    rng, e = random.Random(seed), await boat()
    top, i = await both(e, tmp_path)
    names = [f"{d}{n}.txt" for d in ("", "x/", "y/z/") for n in "abcd"]
    for step in range(25):
        for _ in range(rng.randrange(1, 5)):
            name, data = rng.choice(names), f"{seed}-{step}-{rng.random()}".encode()
            here, there = local(top), await drive(e)
            act = rng.choice(["write here", "write here", "write there", "write there", "delete here", "delete there", "move here", "move there"])
            if act == "write here":
                write(top, name, data, step)
            elif act == "write there":
                await put(e, f"/Work/{name}", data)
            elif act == "delete here" and len(here) > 3 and name in here:
                (top / name).unlink()
            elif act == "delete there" and len(there) > 3 and name in there:
                e.manifest.remove(f"/Work/{name}")
            elif act == "move here" and name in here and not (top / (new := f"m{step}/{rng.random()}")).exists():
                (top / new).parent.mkdir(exist_ok=True)
                os.rename(top / name, top / new)
            elif act == "move there" and name in there:
                e.manifest.mkdirs(f"/Work/n{step}")
                e.manifest.move(f"/Work/{name}", f"/Work/n{step}/{rng.random()}")
        before = {p.read_bytes() for p in top.rglob("*") if p.is_file()} | await stored(e)
        if step % 3 == 0:
            real, left = e.syncs._step, [rng.randrange(1, 9)]

            async def dies(*a, real=real, left=left):
                left[0] -= 1
                if not left[0]:
                    raise OSError("power cut")
                await real(*a)
            e.syncs._step = dies
            await e.syncs.run(i, sure=True)
            e.syncs._step = real
        assert not (await e.syncs.run(i, sure=True))["problem"]
        await e.syncs.run(i, sure=True)
        assert local(top) == await drive(e)
        assert before <= {p.read_bytes() for p in top.rglob("*") if p.is_file()} | await stored(e)
