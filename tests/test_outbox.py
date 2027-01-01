"""Small files written to the drive: the program goes on at once, and nothing gets lost on the way."""

import asyncio
import os
import random
import time

import pytest
from conftest import read, stream
from test_mount import sent, write

from vaultmesh.mount import Files


@pytest.fixture
async def files(boat):
    return Files(await boat(), asyncio.get_running_loop())


def slow(e, seconds=0.5):
    put, calls = e.carrier.put, []

    async def later(*a, **k):
        calls.append(a)
        await asyncio.sleep(seconds)
        return await put(*a, **k)
    e.carrier.put = later
    return calls


def save(files, path, data):
    files.release(path, write(files, path, data))


async def test_programs_do_not_wait_and_files_leave_together(files):
    calls = slow(files.e)
    data = {f"/d/{i}.txt": random.Random(i).randbytes(3000 + i) for i in range(40)}
    await asyncio.to_thread(files.mkdir, "/d", 0)
    t = time.monotonic()

    def work():
        for path, b in data.items():
            save(files, path, b)
            files.utimens(path, (0, 1_700_000_000 * 10**9))
        fh = files.open("/d/7.txt", os.O_RDONLY)  # readable before it is anywhere else
        assert files.read("/d/7.txt", 9999, 0, fh) == data["/d/7.txt"]
        files.release("/d/7.txt", fh)
        assert len(files.readdir("/d", 0)) == 42 and files.getattr("/d/9.txt")["st_size"] == 3009
    await asyncio.to_thread(work)
    assert time.monotonic() - t < 5 and files.e.drive  # 40 times half a second, one after another, would be 20
    await sent(files)
    assert len(calls) < 15
    files.e.cache.clear()
    for path, b in data.items():
        assert await read(files.e, path) == b and files.m.need(path).mtime == 1_700_000_000
    assert not list(files.e.outbox.folder.iterdir()) and not files.drafts and not files.e.outbox.bytes


async def test_changes_while_a_file_is_on_its_way(files):
    slow(files.e, 0.3)

    def work():
        save(files, "/a.txt", b"first version")
        fh = files.open("/a.txt", os.O_RDWR)
        files.write("/a.txt", b"FIRST", 0, fh)
        files.release("/a.txt", fh)
        save(files, "/gone.txt", b"never mind")
        files.unlink("/gone.txt")
        save(files, "/new.tmp", b"document")
        files.rename("/new.tmp", "/doc.txt")
    await asyncio.to_thread(work)
    await sent(files)
    assert await read(files.e, "/a.txt") == b"FIRST version" and await read(files.e, "/doc.txt") == b"document"
    assert {n.name for n in files.m.files()} == {"a.txt", "doc.txt"}
    assert not files.m.local("alerts") and not list(files.e.outbox.folder.iterdir())


async def test_after_a_crash_the_rest_is_sent(boat):
    e = await boat("A")
    files = Files(e, asyncio.get_running_loop())
    await e.receive("/old.txt", stream(b"old"), 3)
    await e.receive("/both.txt", stream(b"old"), 3)

    async def never(*a, **k):
        await asyncio.sleep(3600)
    put, e.carrier.put = e.carrier.put, never
    for path, b in {"/new.txt": b"secret words", "/old.txt": b"newer", "/both.txt": b"mine"}.items():
        await asyncio.to_thread(save, files, path, b)
    raw = [p.read_bytes() for p in e.outbox.folder.iterdir()]
    assert len(raw) == 3 and not any(b"secret" in r or b"new.txt" in r for r in raw)  # nothing readable on this disk
    for i in e.outbox.items:
        i.task and i.task.cancel()
    e.outbox.stop()
    await asyncio.sleep(0.05)
    e.carrier.put = put
    e.outbox = type(e.outbox)(e)  # as after a new start
    await e.receive("/both.txt", stream(b"theirs"), 6)  # changed elsewhere meanwhile
    await e.outbox.tend()
    await sent(files := Files(e, asyncio.get_running_loop()))
    assert await read(e, "/new.txt") == b"secret words" and await read(e, "/old.txt") == b"newer"
    assert await read(e, "/both.txt") == b"theirs"
    other = [n.name for n in e.manifest.files() if n.name.startswith("both") and n.name != "both.txt"]
    assert len(other) == 1 and await read(e, "/" + other[0]) == b"mine"
    assert not list(e.outbox.folder.iterdir())


async def test_without_internet_files_wait(files, monkeypatch):
    pause = asyncio.sleep
    monkeypatch.setattr("vaultmesh.outbox.asyncio.sleep", lambda s: pause(min(s, 0.05)))
    files.e.offline = True
    await asyncio.to_thread(save, files, "/a.txt", b"x")
    await pause(0.5)
    assert files.e.outbox.items and not files.m.files() and files.unsaved()
    files.e.offline = False
    await sent(files)
    assert await read(files.e, "/a.txt") == b"x"


async def test_what_cannot_be_sent_is_kept_and_reported(files, monkeypatch):
    monkeypatch.setattr("vaultmesh.outbox.AGAIN", (0, 0))

    async def broken(*a, **k):
        raise OSError("down")
    files.e.carrier.put = broken
    await asyncio.to_thread(save, files, "/a.txt", b"precious")
    await sent(files)
    await asyncio.sleep(0.05)
    assert [p.read_bytes() for p in (files.e.config.root / "unsent").iterdir()] == [b"precious"]
    assert files.m.local("alerts")[0]["path"] == "/a.txt" and not list(files.e.outbox.folder.iterdir())


async def test_details_follow_every_change(files):
    """Answers from memory must never be older than the list."""
    await files.e.receive("/a.txt", stream(b"abc"), 3)
    size = lambda p="/a.txt": files.getattr(p)["st_size"]  # noqa: E731
    assert await asyncio.to_thread(size) == 3 and await asyncio.to_thread(size) == 3
    await files.e.receive("/a.txt", stream(b"abcd"), 4)
    assert await asyncio.to_thread(size) == 4
    files.m.move("/a.txt", "/b.txt")
    assert await asyncio.to_thread(size, "/B.txt") == 4
    with pytest.raises(OSError):
        await asyncio.to_thread(size)
    await asyncio.to_thread(files.readdir, "/", 0)
    files.m.remove("/b.txt")
    with pytest.raises(OSError):
        await asyncio.to_thread(size, "/b.txt")


async def test_nothing_waits_while_telegram_does_not_answer(files):
    """Saving again, renaming over another file and deleting, all before the first version has arrived."""
    async def never(*a, **k):
        await asyncio.sleep(3600)
    put, files.e.carrier.put = files.e.carrier.put, never

    def work():
        for i in range(5):
            save(files, "/a.txt", b"version %d" % i)
            fh = files.open("/a.txt", os.O_RDWR)
            files.write("/a.txt", b"V", 0, fh)
            files.release("/a.txt", fh)
            save(files, "/a.tmp", b"saved by renaming %d" % i)
            files.rename("/a.tmp", "/doc.txt")
        save(files, "/gone.txt", b"x")
        files.unlink("/gone.txt")
        files.mkdir("/d", 0)
        save(files, "/d/in.txt", b"in a folder")
        files.rename("/d", "/e")
        fh = files.open("/doc.txt", os.O_RDONLY)
        assert files.read("/doc.txt", 99, 0, fh) == b"saved by renaming 4"
        files.release("/doc.txt", fh)
        assert sorted(files.readdir("/", 0)[2:]) == ["a.txt", "doc.txt", "e"] and files.readdir("/e", 0)[2:] == ["in.txt"]
    async with asyncio.timeout(5):
        await asyncio.to_thread(work)
    assert files.e.outbox.waiting() == 3 == files.e.drive.unsaved()
    with pytest.raises(ValueError, match="still waiting"):
        await files.e.sign_out()  # would erase the only copy
    with pytest.raises(ValueError, match="still moving"):
        files.e.keys.lock()
    files.e.outbox.stop()
    await asyncio.sleep(0.1)
    assert files.e.outbox.waiting() == 3 and not (files.e.config.root / "unsent").exists()
    files.e.carrier.put = put
    files.e.outbox.open()
    await files.e.outbox.tend()
    await sent(files)
    got = {files.m.path_of(n): await read(files.e, files.m.path_of(n)) for n in files.m.files()}
    assert got == {"/a.txt": b"Version 4", "/doc.txt": b"saved by renaming 4", "/e/in.txt": b"in a folder"}


async def test_a_small_file_that_grows_large_is_not_overtaken_by_its_old_version(files, monkeypatch):
    monkeypatch.setattr("vaultmesh.outbox.LARGEST", 10)
    calls = slow(files.e, 0.3)

    def work():
        save(files, "/a.txt", b"small")
        fh = files.open("/a.txt", os.O_RDWR)
        files.write("/a.txt", b"now it is large", 0, fh)
        files.release("/a.txt", fh)
    await asyncio.to_thread(work)
    await sent(files)
    await asyncio.sleep(0.5)
    assert calls and await read(files.e, "/a.txt") == b"now it is large" and not files.e.outbox.waiting()


async def test_a_file_written_while_telegram_is_down_arrives_later(files, monkeypatch):
    """A move deletes the original, so giving up early would leave the drive without the file."""
    monkeypatch.setattr("vaultmesh.outbox.AGAIN", (0.05,) * 99)

    async def broken(*a, **k):
        raise OSError("down")
    put, files.e.carrier.put = files.e.carrier.put, broken
    await asyncio.to_thread(save, files, "/a.txt", b"precious")
    await asyncio.sleep(0.5)
    assert (await asyncio.to_thread(files.getattr, "/a.txt"))["st_size"] == 8 and not files.m.local("alerts")
    files.e.carrier.put = put
    await asyncio.to_thread(save, files, "/other.txt", b"is not held up")
    await sent(files)
    assert await read(files.e, "/a.txt") == b"precious" and await read(files.e, "/other.txt") == b"is not held up"


async def test_a_leftover_that_fails_again_is_reported_and_stays(boat, monkeypatch):
    monkeypatch.setattr("vaultmesh.outbox.AGAIN", ())
    e = await boat()
    files = Files(e, asyncio.get_running_loop())

    async def broken(*a, **k):
        await asyncio.sleep(0.2)
        raise OSError("down")
    put, e.carrier.put = e.carrier.put, broken
    await asyncio.to_thread(save, files, "/a.txt", b"precious")
    e.outbox.stop()
    e.outbox.open()
    await e.outbox.tend()
    await sent(Files(e, asyncio.get_running_loop()))
    assert e.outbox.waiting() == 1 and any("/a.txt" in str(line) for line in e.lines)
    e.carrier.put = put
    e.outbox.open()
    await e.outbox.tend()
    await sent(Files(e, asyncio.get_running_loop()))
    assert await read(e, "/a.txt") == b"precious" and not e.outbox.waiting()


async def test_shared_messages_that_are_refused_do_not_strand_the_files(files, monkeypatch):
    """Changes may be put on hold between accepting files and packing them."""
    from contextlib import asynccontextmanager

    from vaultmesh.guard import Frozen

    @asynccontextmanager
    async def refused(batch):
        raise Frozen("on hold")
        yield
    monkeypatch.setattr(files.e, "together", refused)
    await asyncio.to_thread(save, files, "/a.txt", b"precious")
    async with asyncio.timeout(4):
        await sent(files)
    assert await read(files.e, "/a.txt") == b"precious"
