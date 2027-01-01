"""Locking, recovery key, copies of the file list, offline files, folder backups, pausing, and the report."""

import asyncio
import os
import time

import pytest
from conftest import read, stream, until

from vaultmesh import backup, engine, manifest, report, sealing
from vaultmesh.sealing import BLOCK, WrongPassphrase


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


# ---------------------------------------------------------------- vault

async def test_lock_and_unlock_keep_the_sealing_choice(boat):
    e = await boat("a")
    await e.vault_create("long passphrase")
    await put(e, "/s", b"secret")
    e.vault_seal(False)
    await e.vault_lock()
    assert e.locked and not e.config["master_key"]
    with pytest.raises(engine.Locked):
        await read(e, "/s")
    with pytest.raises(engine.Locked):
        await put(e, "/t", b"x")
    await e.pull()  # what the background does while locked
    await e.vault_unlock("long passphrase")
    assert await read(e, "/s") == b"secret" and not e.config["seal_uploads"]


async def test_locks_when_idle_or_with_the_screen_but_never_during_a_transfer(boat, monkeypatch):
    e = await boat("a")
    await e.vault_create("long passphrase")
    await e.configure({"lock_minutes": 5})
    await e._watch_lock()
    assert not e.locked
    e.touched -= 600
    e.transfers["x"] = engine.Transfer("/x", "up", 1)
    await e._watch_lock()
    assert not e.locked
    e.transfers.clear()
    await e._watch_lock()
    assert not e.locked  # the transfer counted as activity
    e.touched -= 600
    await e._watch_lock()
    assert e.locked
    await e.vault_unlock("long passphrase")
    monkeypatch.setattr(engine, "screen_locked", lambda: True)
    await e._watch_lock()
    assert not e.locked
    await e.configure({"lock_with_screen": True})
    await e._watch_lock()
    assert e.locked


async def test_recovery_key_opens_the_vault_on_a_new_computer(boat):
    a = await boat("a")
    await a.vault_create("long passphrase")
    await put(a, "/s", b"secret")
    with pytest.raises(WrongPassphrase):
        await a.vault_recovery_key("wrong passphrase")
    old = await a.vault_recovery_key("long passphrase")
    key = await a.vault_recovery_key("long passphrase")
    await a.vault_change("long passphrase", "another passphrase")
    await a.exchange()
    b = await boat("b")
    assert b.locked
    for bad in (old, "AAAA-BBBB", ""):
        with pytest.raises(WrongPassphrase):
            await b.vault_recover(bad, "third passphrase")
    with pytest.raises(ValueError):
        await b.vault_recover(key, "short")
    assert b.locked
    await b.vault_recover(key.lower().replace("-", " "), "third passphrase")
    assert await read(b, "/s") == b"secret"
    await b.exchange()
    await a.pull()
    assert sealing.unwrap(a.manifest.shared("vault"), "third passphrase") == a._master()
    assert sealing.recover(a.manifest.shared("vault"), key) == a._master()


# ---------------------------------------------------------------- copies of the list

async def test_going_back_to_an_earlier_list(boat):
    e, other = await boat("a"), await boat("b")
    m = e.manifest
    await put(e, "/docs/a.txt", b"first")
    await put(e, "/docs/gone.txt", b"will be purged")
    await put(e, "/b.txt", b"b")
    name = e.history.save()
    assert e.history.save() is None  # nothing changed
    await put(e, "/docs/a.txt", b"second")
    m.move("/docs", "/papers")
    m.remove("/b.txt")
    await put(e, "/new/c.txt", b"c")
    m.move("/papers/a.txt", "/new/a.txt")
    m.remove("/papers/gone.txt")
    await e.empty_trash(next(n.id for n in m.trash() if n.name == "gone.txt"))
    out = await e.history.restore(name)
    assert out["missing"] == ["gone.txt"]
    assert await read(e, "/docs/a.txt") == b"first" and await read(e, "/b.txt") == b"b"
    assert m.find("/papers") is None and m.find("/new") is None
    assert [n.name for n in m.trash() if n.is_dir] == ["new"]
    assert [v.size for v in m.versions(m.find("/docs/a.txt").id)][:1] == [6]
    await e.exchange()
    await other.pull()
    assert await read(other, "/docs/a.txt") == b"first" and other.manifest.find("/new") is None
    before = e.history.rows()[0]["name"]  # made by the restore itself
    await e.history.restore(before)
    assert await read(e, "/new/a.txt") == b"second" and m.find("/b.txt") is None
    for bad in ("../config.json", "2020-01-01 000000.stow"):
        with pytest.raises(ValueError):
            await e.history.restore(bad)


async def test_lists_are_sealed_daily_and_limited(boat, monkeypatch):
    e = await boat("a")
    await e.vault_create("long passphrase")
    await e.configure({"list_backups": 3})
    await put(e, "/private name.txt", b"x")
    await e.history.tend()
    await e.history.tend()
    rows = e.history.rows()
    assert len(rows) == 1 and b"private name" not in (e.history.folder / rows[0]["name"]).read_bytes()
    for _ in range(5):
        e.history.save(always=True)
    assert len(e.history.rows()) == 3


async def test_saving_everything_to_a_folder_continues(boat, tmp_path):
    e = await boat("a")
    big = os.urandom(BLOCK + 9)
    await put(e, "/a/b/big.bin", big)
    await e.receive("/a/old.txt", stream(b"old"), 3, 1.5e9)
    await put(e, "/empty", b"")
    out = tmp_path / "copy"
    e.save_copy("/", str(out))
    await until(lambda: not e.transfers)
    assert (out / "a/b/big.bin").read_bytes() == big and (out / "empty").exists()
    assert abs((out / "a/old.txt").stat().st_mtime - 1.5e9) < 2
    (out / "a/old.txt").unlink()
    seen = []
    fetch = e.cargo.fetch
    e.cargo.fetch = lambda parts, *a: (seen.append(parts), fetch(parts, *a))[1]
    e.save_copy("/", str(out))
    await until(lambda: not e.transfers)
    assert len(seen) == 1 and (out / "a/old.txt").read_bytes() == b"old" and not list(out.rglob("*.partial"))
    e.save_copy("/", "relative")
    await until(lambda: any(t.state == "failed" for t in e.transfers.values()))


# ---------------------------------------------------------------- offline files

async def test_kept_files_open_when_telegram_is_unreachable(boat):
    e = await boat("a")
    data = os.urandom(3 * BLOCK + 5)
    await put(e, "/trip/film.mkv", data)
    await put(e, "/other", b"other")
    off, node = e.offline_files, e.manifest.find("/trip")
    off.pin(node, True)
    assert off.state(e.manifest.find("/trip/film.mkv"), e.manifest) == "waiting"
    await off.tend()
    assert off.state(node, e.manifest) == "here" and len(data) <= off.held < len(data) + 200 and off.state(e.manifest.find("/other"), e.manifest) == ""
    e.cache.clear()

    async def down(*a):
        raise ConnectionError("no network")
    block, e.carrier.block = e.carrier.block, down
    assert await read(e, "/trip/film.mkv") == data and await read(e, "/trip/film.mkv", BLOCK - 3, BLOCK + 4) == data[BLOCK - 3:BLOCK + 4]
    e.carrier.block = block
    await put(e, "/trip/later", b"later")  # new files in a kept folder follow
    await off.tend()
    assert len(list(off.root.iterdir())) == 2
    off.pin(node, False)
    await off.tend()
    assert not list(off.root.iterdir()) and await read(e, "/trip/film.mkv") == data


async def test_an_interrupted_offline_download_continues(boat):
    e = await boat("a")
    data = os.urandom(8 * BLOCK + 5)
    await put(e, "/film.mkv", data)
    e.offline_files.pin(e.manifest.find("/film.mkv"), True)
    block, asked = e.carrier.block, []

    async def flaky(c, m, i):
        asked.append(i)
        if i == 7 and len(asked) < 10:
            raise ConnectionError("gone")
        return await block(c, m, i)
    e.carrier.block = flaky
    with pytest.raises(ConnectionError):
        await e.offline_files.tend()
    asked.clear()
    asked += [0] * 10
    await e.offline_files.tend()
    assert min(asked[10:]) == 6
    e.cache.clear()
    e.carrier.block = None
    assert await read(e, "/film.mkv") == data


async def test_a_kept_sealed_file_stays_sealed(boat):
    e = await boat("a")
    await e.vault_create("long passphrase")
    await put(e, "/s", b"top secret words")
    e.offline_files.pin(e.manifest.find("/s"), True)
    await e.offline_files.tend()
    assert b"secret" not in b"".join(f.read_bytes() for f in e.offline_files.root.iterdir())
    e.cache.clear()
    assert await read(e, "/s") == b"top secret words"


# ---------------------------------------------------------------- folder backups

@pytest.fixture
def folder(tmp_path):
    top = tmp_path / "My Documents"
    for path, text in {"a.txt": "a", "sub/b.txt": "b", "node_modules/x/y.js": "no", "~$draft.docx": "no", "secret/keep.txt": "keep",
                       "secret/no.key": "no", "logs/1.log": "no", "logs/keep.log": "keep"}.items():
        (top / path).parent.mkdir(parents=True, exist_ok=True)
        (top / path).write_text(text)
    (top / ".driveignore").write_text("# mine\n*.key\nlogs/*.log\n!logs/keep.log\n")
    for f in top.rglob("*"):
        os.utime(f, (1.6e9, 1.6e9))
    return top


async def test_backup_copies_new_and_changed_files_only(boat, folder):
    e = await boat("a")
    to = e.backups.add(str(folder))["to"]
    with pytest.raises(ValueError):
        e.backups.add(str(folder))
    await e.backups.run()
    names = sorted(e.manifest.path_of(n)[len(to):] for n in e.manifest.files())
    assert names == ["/.driveignore", "/a.txt", "/logs/keep.log", "/secret/keep.txt", "/sub/b.txt"]
    puts, put_ = [], e.carrier.put

    async def counting(*a, **k):
        puts.append(a)
        return await put_(*a, **k)
    e.carrier.put = counting
    await e.backups.run()
    assert not puts
    (folder / "a.txt").write_text("changed")
    os.utime(folder / "a.txt", (1.7e9, 1.7e9))
    (folder / "sub/b.txt").unlink()
    await e.backups.run()
    assert len(puts) == 1 and await read(e, f"{to}/a.txt") == b"changed" and await read(e, f"{to}/sub/b.txt") == b"b"
    assert [v.size for v in e.manifest.versions(e.manifest.find(f"{to}/a.txt").id)] == [1]
    assert e.backups.rows()[0]["files"] == 4 and not e.backups.rows()[0]["problem"]


async def test_backup_waits_when_changes_are_not_allowed(boat, folder):
    e = await boat("a")
    e.backups.add(str(folder))
    await e.configure({"read_only": True})
    await e.backups.run()
    assert "Read-only" in e.backups.rows()[0]["problem"] and not e.manifest.files()
    assert not list((e.carrier.root / "hold").glob("*.bin"))
    await e.configure({"read_only": False})
    await e.backups.run()
    assert len(e.manifest.files()) == 5
    folder.rename(folder.with_name("moved"))
    await e.backups.run()
    assert "not there" in e.backups.rows()[0]["problem"] and len(e.manifest.files()) == 5


def test_a_file_still_being_written_waits(tmp_path):
    (tmp_path / "x").write_text("x")
    found, unread = backup.scan(tmp_path, [])
    assert [f[0] for f in found] == ["x"] and not unread
    assert backup.scan(tmp_path, [tmp_path / "x"])[0] == []


# ---------------------------------------------------------------- transfers

async def test_pause_resume_and_first(boat):
    e = await boat("a")

    async def slow():
        for _ in range(20):
            yield b"x" * 1000
            await asyncio.sleep(0.01)
    e.pause(True)
    jobs = [asyncio.create_task(e.receive(f"/{i}", slow(), 20_000)) for i in range(2)]
    await asyncio.sleep(0.4)
    assert [t.done for t in e.transfers.values()] == [0, 0]
    e.prefer(list(e.transfers)[1], True)
    e.pause(False)
    await jobs[1]
    assert not jobs[0].done()
    await jobs[0]
    assert await read(e, "/0") == b"x" * 20_000


# ---------------------------------------------------------------- views and report

async def test_recent_frequent_and_forgotten(boat, monkeypatch):
    e = await boat("a")
    m = e.manifest
    monkeypatch.setattr(manifest, "FORGOTTEN_SIZE", 3)
    for n in ("one", "two", "three", "four.txt"):
        await put(e, f"/{n}", n.encode())
    ids = {n.name: n.id for n in m.files()}
    now = time.time()
    for at, name in enumerate(("one", "one", "one", "two", "four.txt")):
        m._now = lambda at=at: now + at
        m.opened(ids[name])
    assert [n.name for n in m.search("is:recent")] == ["four.txt", "two", "one"]
    assert m.search("is:frequent")[0].name == "one"
    assert [n.name for n in m.search("four is:recent ext:txt")] == ["four.txt"]
    assert not m.search("is:forgotten")
    m._now = lambda: now + 100 * 86400
    m.opened(ids["one"])
    assert [n.name for n in m.search("is:forgotten")] == ["four.txt", "three", "two"]
    with pytest.raises(ValueError):
        m.search("is:nonsense")


async def test_the_report_names_nobody_and_nothing(boat):
    e = await boat("Utkarsh")
    e.user = {"id": 991234567, "name": "Private Person", "username": "handle", "phone": "919876543210"}
    await put(e, "/Tax/hidden file.txt", b"x")
    e.log("Drive mounted at C:\\Users\\someone\\Private")
    e.log("Private Person did something")
    e.config.update(api_id=1234567, api_hash="ab" * 16)
    text = await report.write(e)
    for word in ("Private", "Person", "handle", "9876543210", "991234567", "hidden", "Tax", "someone", "abab", "1234567", str(e.config.root)):
        assert word not in text, word
    assert "files 1" in text and "Drive mounted" in text
