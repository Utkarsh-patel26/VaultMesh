"""The drive's file system without a real drive: its methods are called as WinFsp would, from another thread."""

import asyncio
import errno
import os
import random

import pytest
from conftest import read, stream

from vaultmesh import mount
from vaultmesh.mount import Files

MB = 1 << 20


@pytest.fixture
async def files(boat):
    e = await boat()
    return Files(e, asyncio.get_running_loop())


async def sent(files):
    """Everything that waited in the outbox has arrived or was given up."""
    async with asyncio.timeout(20):
        while files.e.outbox.items or any(d.posted for d in files.drafts.values()):
            await asyncio.sleep(0.02)


def write(fs, path, data, order=None, declare=False, step=100_000):
    fh = fs.create(path, 0o777)
    if declare:
        fs.truncate(path, len(data), fh)
    spots = list(range(0, len(data), step))
    for at in order(spots) if order else spots:
        fs.write(path, data[at:at + step], at, fh)
    return fh


def swapped(spots):
    """Neighbours change places, as when Windows sends several blocks at once."""
    return [s for i in range(0, len(spots), 2) for s in reversed(spots[i:i + 2])]


def fails(code, fn, *args):
    with pytest.raises(OSError) as e:
        fn(*args)
    assert e.value.errno == code


@pytest.mark.parametrize("limit", [10 * MB, MB])  # held in memory, streamed
@pytest.mark.parametrize("declare", [True, False])
async def test_blocks_may_arrive_out_of_order(files, monkeypatch, limit, declare):
    monkeypatch.setattr(mount, "IN_MEMORY", limit)
    data = random.Random(1).randbytes(3 * MB + 17)

    def work():
        fh = write(files, "/a.bin", data, swapped, declare)
        assert files.getattr("/a.bin")["st_size"] == len(data)
        stored, safe = files.call(files.m.find, "/a.bin"), list(files.e.outbox.folder.glob("*")) if files.e.outbox.folder.exists() else []
        assert bool(stored or safe) == declare  # an announced size is stored, or safe on the disk, before the last write returns
        files.release("/a.bin", fh)
        fh = files.open("/A.BIN", os.O_RDONLY)
        assert files.read("/a.bin", MB, 2 * MB, fh) == data[2 * MB:3 * MB]
        assert files.read("/a.bin", MB, 3 * MB, fh) == data[3 * MB:]
        assert files.read("/a.bin", MB, 9 * MB, fh) == b""
        files.release("/a.bin", fh)
    await asyncio.to_thread(work)
    await sent(files)
    assert await read(files.e, "/a.bin") == data
    assert not files.drafts and not files.open_files and not files.e.transfers


async def test_edit_in_place(files, monkeypatch):
    await files.e.receive("/doc.txt", stream(b"hello world"), 11)

    def work():
        fh = files.open("/doc.txt", os.O_RDWR)
        assert files.read("/doc.txt", 5, 0, fh) == b"hello"
        files.write("/doc.txt", b"W", 6, fh)
        files.write("/doc.txt", b"!", 13, fh)
        assert files.read("/doc.txt", 99, 0, fh) == b"hello World\0\0!"
        files.truncate("/doc.txt", 12, fh)
        files.release("/doc.txt", fh)
        files.truncate("/doc.txt", 11)
        asyncio.run_coroutine_threadsafe(sent(files), files.loop).result()
        monkeypatch.setattr(mount, "IN_MEMORY", 5)
        fh = files.open("/doc.txt", os.O_RDWR)
        fails(errno.EACCES, files.write, "/doc.txt", b"x", 0, fh)
        files.release("/doc.txt", fh)
    await asyncio.to_thread(work)
    assert await read(files.e, "/doc.txt") == b"hello World"


async def test_a_copy_that_stops_leaves_nothing(files, monkeypatch):
    monkeypatch.setattr(mount, "IN_MEMORY", MB)

    def work():
        for path, end in (("/closed", files.release), ("/deleted", None)):
            fh = files.create(path, 0)
            files.truncate(path, 9 * MB, fh)
            files.write(path, b"x" * MB, 0, fh)
            if end is None:
                files.unlink(path)
                fails(errno.EIO, files.write, path, b"x", MB, fh)
            files.release(path, fh)
            fails(errno.ENOENT, files.getattr, path)
    await asyncio.to_thread(work)
    assert not files.m.files() and not files.drafts


@pytest.mark.skipif(os.name != "nt", reason="only WinFsp locks files that way")
async def test_a_file_in_transit_cannot_be_opened(files, monkeypatch):
    """Explorer asks about a file while copying it; that request must end at once."""
    monkeypatch.setattr(mount, "IN_MEMORY", MB)

    def work():
        fh = files.create("/big", 0)
        files.truncate("/big", 3 * MB, fh)
        files.write("/big", b"x" * MB, 0, fh)
        assert files.getattr("/big")["st_size"] == 3 * MB
        fails(errno.EACCES, files.open, "/big", os.O_RDONLY)
        files.write("/big", b"x" * 2 * MB, MB, fh)  # the last block: stored now
        files.release("/big", files.open("/big", os.O_RDONLY))
        files.release("/big", fh)
    await asyncio.to_thread(work)
    assert files.m.need("/big").size == 3 * MB


async def test_a_failed_upload_is_reported_or_kept(files, monkeypatch):
    monkeypatch.setattr("vaultmesh.outbox.AGAIN", (0, 0))
    monkeypatch.setattr("vaultmesh.outbox.LARGEST", 7)
    async def broken(*a, **k):
        raise OSError("down")
    files.e.carrier.put = broken

    def work():
        fails(errno.EIO, write, files, "/moved.bin", b"precious", None, True)
        fh = write(files, "/saved.txt", b"typed")
        files.release("/saved.txt", fh)
    await asyncio.to_thread(work)
    await sent(files)
    await asyncio.sleep(0.05)
    kept = list((files.e.config.root / "unsent").iterdir())
    assert len(kept) == 1 and kept[0].read_bytes() == b"typed"
    assert [a["path"] for a in files.e.manifest.local("alerts")] == ["/saved.txt"] and not files.m.files()


async def test_folders_names_and_saving_by_renaming(files):
    def work():
        files.mkdir("/d", 0)
        fails(errno.EEXIST, files.mkdir, "/D", 0)
        fh = write(files, "/d/new.tmp", b"two")
        assert files.readdir("/d", 0)[2:] == ["new.tmp"]
        files.rename("/d/new.tmp", "/d/doc.txt")  # still open
        files.release("/d/new.tmp", fh)
        fails(errno.ENOTEMPTY, files.rmdir, "/d")
        files.rename("/d", "/e")
        files.utimens("/e/doc.txt", (0, 1_700_000_000 * 10**9))
        assert files.getattr("/e/doc.txt")["st_mtime"] == 1_700_000_000 * 10**9
        files.unlink("/e/doc.txt")
        files.rmdir("/e")
        assert files.readdir("/", 0) == [".", ".."]
        files.release("/x", files.create("/empty", 0))
    await asyncio.to_thread(work)
    assert files.m.need("/empty").size == 0
    files.e.config.update(read_only=True)
    await asyncio.to_thread(lambda: fails(errno.EACCES, files.create, "/no", 0))


async def test_reading_ahead(files):
    data = random.Random(2).randbytes(6 * MB)
    await files.e.receive("/v.mp4", stream(data), len(data))
    asked = []
    block = files.e.carrier.block

    async def spy(chat, msg, i):
        asked.append(i)
        return await block(chat, msg, i)
    files.e.carrier.block = spy

    def work():
        fh = files.open("/v.mp4", os.O_RDONLY)
        out = b"".join(files.read("/v.mp4", MB, at, fh) for at in range(0, len(data), MB))
        files.release("/v.mp4", fh)
        return out
    assert await asyncio.to_thread(work) == data
    assert sorted(asked) == list(range(12))  # every block once, although reads and read-ahead overlap


windows = pytest.mark.skipif(os.name != "nt", reason="only WinFsp locks files that way")


@windows
async def test_a_file_being_copied_out_refuses_others_but_a_playing_one_does_not(files, monkeypatch):
    data = bytes(4 * MB)
    await files.e.receive("/v.mkv", stream(data), len(data))
    block, gate = files.e.carrier.block, asyncio.Event()

    async def slow(*a):
        await gate.wait()
        return await block(*a)
    files.e.carrier.block = slow
    fh = await asyncio.to_thread(files.open, "/v.mkv", os.O_RDONLY)
    one = asyncio.create_task(asyncio.to_thread(files.read, "/v.mkv", MB, 0, fh))
    await asyncio.sleep(0.1)
    await asyncio.to_thread(lambda: files.release("/v.mkv", files.open("/v.mkv", os.O_RDONLY)))
    two = asyncio.create_task(asyncio.to_thread(files.read, "/v.mkv", MB, MB, fh))
    await asyncio.sleep(0.1)
    await asyncio.to_thread(lambda: fails(errno.EACCES, files.open, "/V.mkv", os.O_RDONLY))
    gate.set()
    await asyncio.gather(one, two)
    await asyncio.sleep(0.4)
    await asyncio.to_thread(lambda: files.release("/v.mkv", files.open("/v.mkv", os.O_RDONLY)))


async def test_deleting_a_file_while_it_is_stored_is_not_a_failure(files):
    async def slow(*a, **k):
        await asyncio.sleep(30)
    put, files.e.carrier.put = files.e.carrier.put, slow
    fh = await asyncio.to_thread(write, files, "/probe.tmp", b"x")
    closing = asyncio.create_task(asyncio.to_thread(files.release, "/probe.tmp", fh))
    await asyncio.sleep(0.2)
    await asyncio.to_thread(files.unlink, "/probe.tmp")
    await closing
    await asyncio.sleep(0)
    files.e.carrier.put = put
    assert not files.e.manifest.local("alerts") and not files.drafts and not (files.e.config.root / "unsent").exists()


async def test_a_large_file_that_was_stored_cannot_grow(files, monkeypatch):
    """The upload is over, so more bytes have nowhere to go. The program must hear that, and the file must survive."""
    monkeypatch.setattr("vaultmesh.mount.IN_MEMORY", MB)
    data = bytes(3 * MB)
    fh = await asyncio.to_thread(write, files, "/big.bin", data)
    draft = files.open_files[fh][0]
    await asyncio.to_thread(draft.save)
    await asyncio.to_thread(lambda: fails(errno.EACCES, files.write, "/big.bin", b"more", len(data), fh))
    await asyncio.to_thread(files.release, "/big.bin", fh)
    assert files.e.manifest.find("/big.bin").size == len(data) and not files.e.manifest.local("alerts")


async def test_outside_windows_closing_reports_a_failed_upload(files, monkeypatch):
    monkeypatch.setattr("vaultmesh.mount.WINDOWS", False)
    monkeypatch.setattr("vaultmesh.outbox.LARGEST", 0)  # larger files than those the outbox takes

    async def broken(*a, **k):
        raise OSError("down")
    put, files.e.carrier.put = files.e.carrier.put, broken
    fh = await asyncio.to_thread(write, files, "/a.txt", b"x")
    await asyncio.to_thread(lambda: fails(errno.EIO, files.flush, "/a.txt", fh))
    await asyncio.to_thread(files.release, "/a.txt", fh)
    assert files.e.manifest.find("/a.txt") is None
    files.e.carrier.put = put
    fh = await asyncio.to_thread(write, files, "/a.txt", b"x")
    await asyncio.to_thread(files.flush, "/a.txt", fh)
    assert files.e.manifest.find("/a.txt").size == 1  # before `mv` deletes the original


async def test_a_file_deleted_while_open_goes_to_the_trash_under_its_name(files):
    await files.e.receive("/note.txt", stream(b"hello"), 5)
    fh = await asyncio.to_thread(files.open, "/note.txt", os.O_RDONLY)
    await asyncio.to_thread(files.rename, "/note.txt", "/.fuse_hidden0001")
    assert (await asyncio.to_thread(files.getattr, "/.fuse_hidden0001"))["st_size"] == 5
    assert await asyncio.to_thread(files.read, "/.fuse_hidden0001", 5, 0, fh) == b"hello"
    assert ".fuse_hidden0001" not in await asyncio.to_thread(files.readdir, "/", 0)
    await asyncio.to_thread(files.unlink, "/.fuse_hidden0001")
    assert files.e.manifest.find("/note.txt") is None and [t.name for t in files.e.manifest.trash()] == ["note.txt"]


async def test_a_date_set_during_a_long_upload_is_kept(files, monkeypatch):
    monkeypatch.setattr("vaultmesh.mount.IN_MEMORY", MB)
    fh = await asyncio.to_thread(write, files, "/big.bin", bytes(3 * MB))
    await asyncio.to_thread(files.utimens, "/big.bin", (int(1.6e18), int(1.6e18)))
    await asyncio.to_thread(files.release, "/big.bin", fh)
    assert files.e.manifest.find("/big.bin").mtime == 1.6e9


async def test_a_copy_is_sent_while_it_arrives_and_can_still_be_edited(files, monkeypatch):
    monkeypatch.setattr(mount, "AHEAD", MB)
    data = random.Random(4).randbytes(6 * MB + 5)
    seen, real = [], files.e.cargo.stow

    async def stow(source, *a, **k):
        async def count():
            async for c in source:
                seen.append(len(c))
                yield c
        return await real(count(), *a, **k)
    monkeypatch.setattr(files.e.cargo, "stow", stow)

    def work():
        fh = files.create("/a.bin", 0o777)
        files.truncate("/a.bin", len(data), fh)
        for at in range(0, 5 * MB, MB):
            files.write("/a.bin", data[at:at + MB], at, fh)
        assert sum(seen) >= 3 * MB  # most of it left before the end
        files.write("/a.bin", data[5 * MB:], 5 * MB, fh)
        assert files.call(files.m.find, "/a.bin").size == len(data)
        files.write("/a.bin", b"edited", 10, fh)  # the same program goes on
        files.release("/a.bin", fh)
    await asyncio.to_thread(work)
    files.e.cache.clear()
    assert await read(files.e, "/a.bin") == data[:10] + b"edited" + data[16:]
    assert not files.e.transfers and not files.drafts


@pytest.mark.parametrize("seed", range(6))
async def test_any_order_of_writes_gives_the_same_file(files, monkeypatch, seed):
    """Programs that announce a size, jump about, go back and cut. Compared with an ordinary buffer."""
    monkeypatch.setattr(mount, "AHEAD", 200_000)
    r, model = random.Random(seed), bytearray()

    def work():
        fh = files.create("/x", 0o777)
        size = r.randrange(300_000, 2_000_000)
        files.truncate("/x", size, fh)
        model.extend(bytes(size))
        at = 0
        while at < size:
            if r.random() < 0.08:
                spot, d = r.randrange(size), r.randbytes(r.randrange(1, 50_000))
                d = d[:size - spot]
                files.write("/x", d, spot, fh)
                model[spot:spot + len(d)] = d
            elif r.random() < 0.02:
                size = r.randrange(at, size) + 1
                files.truncate("/x", size, fh)
                del model[size:]
            d = r.randbytes(r.randrange(1, 200_000))[:size - at]
            if d:
                files.write("/x", d, at, fh)
                model[at:at + len(d)] = d
            at += max(len(d), 1)
        files.release("/x", fh)
    await asyncio.to_thread(work)
    await sent(files)
    files.e.cache.clear()
    assert await read(files.e, "/x") == model
    assert not files.e.transfers and not files.drafts
