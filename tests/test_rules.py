"""Rules about how long things stay, where files go, when transfers run, and what other programs may do."""

import asyncio
import os
import time

import aiohttp
import pytest
from conftest import read, stream, until

from vaultmesh import access, retention, sorter
from vaultmesh.manifest import Manifest
from vaultmesh.server import Server

DAY = 86400


async def put(e, path, data=b"hello", **k):
    return await e.receive(path, stream(data), len(data), **k)


def versions_at(m, path, ages, now):
    """A file replaced once at each age in days."""
    for i, age in enumerate(sorted(ages, reverse=True)):
        m._now = lambda age=age: now - age * DAY
        m.put(path, i + 1, [{"c": "hold", "m": 1000 + i, "n": i + 1, "o": 1}])
    m._now = lambda: now
    return m.find(path)


def test_rules_belong_to_the_closest_folder():
    now = 1_800_000_000
    m = Manifest(":memory:", "a", now=lambda: now)
    m.mkdirs("/Backup/pc")
    m.mkdirs("/Other")
    m.share("keep:1", retention.clean("/Backup", 30, 365, 0, True))
    m.share("keep:2", retention.clean("/Backup/pc/", 5, 5, 2))
    for p in ("/Backup/a", "/Backup/pc/b", "/Other/c", "/BackupX"):
        m._now = lambda: now - 10 * DAY
        m.put(p, 1, [{"c": "hold", "m": hash(p) % 999, "n": 1, "o": 1}])
        m.remove(p)
    assert {n.name for n in retention.due(m, 7, now)} == {"b", "c", "BackupX"}
    assert {n.name for n in retention.due(m, 7, now + 21 * DAY)} == {"a", "b", "c", "BackupX"}


def test_versions_thin_out_with_age():
    now = 1_800_000_000
    m = Manifest(":memory:", "a", now=lambda: now)
    m.mkdirs("/B")
    m.share("keep:1", retention.clean("/B", 30, 100, 0, True))
    n = versions_at(m, "/B/f", [0, 0.1, 0.2, 1, 1.1, 10.0, 10.05, 10.1, 12, 40, 41, 60, 150, 160], now)
    m.purge(retention.due(m, 7, now))
    left = sorted((now - v.dead) / DAY for v in m.versions(n.id))
    assert [round(x, 2) for x in left[:5]] == [0, 0.1, 0.2, 1, 1.1]          # all of the last week
    assert len([x for x in left if 9 < x < 11]) <= 2 and len([x for x in left if 39 < x < 42]) == 1
    assert max(left) < 100
    m.share("keep:1", retention.clean("/B", 30, 100, 3))
    m.purge(retention.due(m, 7, now))
    assert len(m.versions(n.id)) == 3


async def test_a_folder_as_it_was(boat):
    e = await boat()
    m, now = e.manifest, time.time()
    await put(e, "/B/same.txt", b"same")
    await put(e, "/B/x/changed.txt", b"old")
    await put(e, "/B/deleted.txt", b"gone")
    m.db.execute("UPDATE nodes SET ctime=?", (now - 5 * DAY,))
    await put(e, "/B/x/changed.txt", b"new")
    await put(e, "/B/later.txt", b"later")
    m.remove("/B/deleted.txt")
    out = e.history.folder_as_of("/B", now - DAY)
    assert out["files"] == 3
    top = out["path"]
    assert await read(e, f"{top}/x/changed.txt") == b"old" and await read(e, f"{top}/deleted.txt") == b"gone"
    assert await read(e, f"{top}/same.txt") == b"same" and m.find(f"{top}/later.txt") is None
    await e.empty_trash()
    assert await read(e, f"{top}/x/changed.txt") == b"old"
    with pytest.raises(ValueError):
        e.history.folder_as_of("/B", now - 30 * DAY)


async def test_going_back_reaches_files_that_left_the_trash(boat):
    e = await boat()
    await e.configure({"trash_days": 0, "restore_days": 7})
    await put(e, "/x.txt", b"precious")
    name = e.history.save(always=True)
    e.manifest.remove("/x.txt")
    await asyncio.sleep(0.01)
    await e.sweep()
    assert not e.manifest.trash()
    out = await e.history.restore(name)
    assert out["missing_count"] == 0 and await read(e, "/x.txt") == b"precious"
    await e.sweep()
    e.cache.clear()
    assert await read(e, "/x.txt") == b"precious"
    e.manifest.remove("/x.txt")
    await e.empty_trash()  # asked for by hand: gone at once
    assert (await e.history.restore(name))["missing_count"] == 1


async def test_files_sort_themselves(boat):
    e = await boat()
    m = e.manifest
    m.share("sort:1", sorter.clean("/Inbox", "/Media/{kind}/{year}-{month}", kind="Photos"))
    m.share("sort:2", sorter.clean("/Inbox", "/Bills", pattern=r"^invoice.*\.pdf$"))
    when = time.mktime((2025, 3, 9, 12, 0, 0, 0, 0, -1))
    for p in ("/Inbox/a.jpg", "/Inbox/Invoice 7.PDF", "/Inbox/notes.txt", "/Inbox/sub/b.jpg"):
        await e.receive(p, stream(b"x"), 1, when)
    assert sorter.run(m) == 0  # too fresh
    m.put("/Media/Photos/2025-03/a.jpg", 0, []) if m.mkdirs("/Media/Photos/2025-03") else None
    assert sorter.run(m, time.time() + 61) == 2
    names = {m.path_of(n) for n in m.files()}
    assert names == {"/Media/Photos/2025-03/a.jpg", "/Media/Photos/2025-03/a (2).jpg", "/Bills/Invoice 7.PDF", "/Inbox/notes.txt", "/Inbox/sub/b.jpg"}
    assert sorter.run(m, time.time() + 99) == 0
    for bad in ({"pattern": "("}, {"to": "/{nope}"}, {"to": "/"}):
        with pytest.raises(ValueError):
            sorter.clean(**{"folder": "/", "to": "/x"} | bad)


async def test_priorities_order_the_queue(boat):
    e = await boat()
    order = []

    async def source(name, gate):
        yield b"a"
        await gate.wait()
        yield b"b"
        order.append(name)
    gates = {n: asyncio.Event() for n in "lnh"}
    jobs = [asyncio.create_task(e.receive(f"/{n}", source(n, gates[n]), 2, level=v)) for n, v in (("l", -1), ("n", 0), ("h", 0))]
    await until(lambda: len(e.transfers) == 3)
    e.prioritise(next(t.id for t in e.transfers.values() if t.path == "/h"), 1)
    gates["l"].set()
    gates["n"].set()
    await asyncio.sleep(0.5)
    assert not any(e.manifest.find(p) for p in ("/l", "/n", "/h"))
    gates["h"].set()
    await asyncio.gather(*jobs)
    stored = sorted(e.manifest.files(), key=lambda n: n.stamp)
    assert [n.name for n in stored] == ["h", "n", "l"]


async def test_a_change_is_backed_up_soon(boat, tmp_path):
    e = await boat()
    e.config.update(backup_minutes=1440)
    top = tmp_path / "docs"
    (top / "node_modules").mkdir(parents=True)
    e.backups.add(str(top))
    assert any(r["folder"] == e.config["backups"][0]["to"] for r in e.manifest.shared_prefix("keep:").values())
    await e.backups.run()
    e.backups._ran = -1000
    e.backups.watch()
    await asyncio.sleep(1.5)  # until the system reports changes
    far = e.backups._next
    (top / "node_modules" / "x").write_text("ignored")
    await asyncio.sleep(3)
    assert e.backups._next == far
    (top / "a.txt").write_text("hi")
    await until(lambda: e.backups._next < far, 10)
    e.backups._watcher.cancel()


async def test_saving_a_large_file_continues_where_it_stopped(boat, tmp_path):
    e = await boat()
    data = os.urandom(6_000_000)
    await put(e, "/big.bin", data)
    fetch, asked = e.cargo.fetch, []

    async def breaks(parts, start, end):
        asked.append(start)
        async for c in fetch(parts, start, end):
            yield c
            if start == 0:
                raise ConnectionResetError("gone")
    e.cargo.fetch = breaks
    out = tmp_path / "out"
    e.save_copy("/", str(out))
    await until(lambda: not e.transfers, 10)
    assert not (out / "big.bin").exists() and list(out.glob("*.partial"))
    await e.stop()
    e = await boat()
    fetch = e.cargo.fetch
    e.cargo.fetch = lambda parts, a, b: (asked.append(a), fetch(parts, a, b))[1]
    e.manifest.set_local("saving", {"path": "/", "folder": str(out)})  # as after a crash
    await e._resume_copy()
    await until(lambda: not e.transfers, 10)
    assert asked[0] == 0 and asked[1] > 0
    assert (out / "big.bin").read_bytes() == data and not list(out.glob("*.partial")) and e.manifest.local("saving") is None


async def test_keys_for_other_programs(boat):
    e = await boat()
    await put(e, "/a.txt", b"text")
    srv = Server(e)
    base = f"http://127.0.0.1:{await srv.start()}"
    rk, wk = (await srv.act_make_key("reader"))["key"], (await srv.act_make_key("writer", True))["key"]
    assert rk not in (e.config.root / "config.json").read_text() and "hash" not in str(e.state()["api_keys"])
    try:
        async with aiohttp.ClientSession() as s:
            async def ask(method, path, key, **k):
                async with s.request(method, base + path, headers={"Authorization": f"Bearer {key}"}, **k) as r:
                    return r.status, await r.read()
            assert (await ask("GET", "/api/file?path=/a.txt", rk)) == (200, b"text")
            status, body = await ask("GET", "/api/state", rk)
            assert status == 200 and b"api_id" not in body
            assert (await ask("GET", "/api/list", "wrong"))[0] == 401
            assert (await ask("PUT", "/api/file?path=/b.txt", rk, data=b"b"))[0] == 403
            assert (await ask("PUT", "/api/file?path=/b.txt", wk, data=b"b"))[0] == 200
            assert (await ask("POST", "/api/do/delete", wk, json={"paths": ["/b.txt"]}))[0] == 200
            for path in ("/", "/api/chats", "/api/live", "/api/report", "/api/safety"):
                assert (await ask("GET", path, wk))[0] == 403
            for action in ("make_key", "quit", "sign_out", "settings", "vault_unlock", "empty_trash"):
                assert (await ask("POST", f"/api/do/{action}", wk, json={}))[0] == 403
            await srv.act_drop_key(e.config["api_keys"][0]["id"])
            assert (await ask("GET", "/api/list", rk))[0] == 401
    finally:
        await srv.stop()
    assert not access.allowed({"write": True}, "POST", "/api/do/../do/quit")
