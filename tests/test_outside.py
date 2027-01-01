"""The world around: access log, webhooks, battery and network, casting, sticks, repositories, the command line."""

import asyncio
import json
import shutil
import subprocess
import threading

import aiohttp
import pytest
from aiohttp import web
from conftest import read, stream, until

from vaultmesh import backup, places, runtime
from vaultmesh.carrier import telegram
from vaultmesh.server import Server


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


async def test_access_log_notices_changes(boat):
    e = await boat()
    n = await put(e, "/secret plan.txt", b"x")
    e.notices.write("open", n.id)
    e.notices.write("vault_unlock", "refused")
    assert [r["action"] for r in e.notices.rows()] == ["vault_unlock", "open"]
    file = next(e.notices.folder.glob("*.jsonl"))
    text = file.read_text()
    assert "secret plan" not in text
    e.notices._log = None
    e.notices.open_log()  # an untouched log is accepted again
    assert not e.notices.broken
    for bad in (text.splitlines(True)[0], text.replace("refused", "ok"), ""):  # cut short, altered, emptied
        file.write_text(bad, newline="\n")
        e.notices.broken, e.notices._log = "", None
        e.notices.open_log()
        assert e.notices.broken and [r["action"] for r in e.notices.rows()] == ["log-damaged"]
        e.notices.write("open", n.id)
        file = next(e.notices.folder.glob("*.jsonl"))
        text = file.read_text()


async def test_server_writes_the_log(boat):
    e = await boat()
    s = Server(e)
    base = f"http://127.0.0.1:{await s.start()}"
    try:
        async with aiohttp.ClientSession(cookies={f"vaultmesh_{s.port}": s.ticket}) as c:
            await put(e, "/a", b"1")
            await c.post(base + "/api/do/delete", json={"paths": ["/a"]})
            await c.post(base + "/api/do/vault-unlock", json={"passphrase": "no"})
            async with c.get(base + "/api/audit") as r:
                rows = (await r.json())["rows"]
        async with aiohttp.ClientSession(headers={"Authorization": "Bearer stow_wrong"}) as c:
            await c.get(base + "/api/list")
        assert [(r["action"], r["outcome"]) for r in rows] == [("vault_unlock", "refused"), ("delete", "ok")]
        assert e.notices.rows()[0] | {"at": 0} == {"at": 0, "action": "key", "outcome": "refused"}
    finally:
        await s.stop()


async def test_webhook(boat):
    got = []

    async def take(request):
        got.append((await request.json(), request.headers["X-VaultMesh-Signature"]))
        return web.Response()
    app = web.Application()
    app.router.add_post("/x", take)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/x"
    e = await boat()
    try:
        secret = e.notices.set_hook(None, url)["secret"]
        await put(e, "/private name.txt", b"abc")
        await until(lambda: got)
        assert got[0][0]["event"] == "upload" and got[0][0]["bytes"] == 3 and "private" not in json.dumps(got)
        assert secret not in json.dumps(e.state()) and secret not in (e.config.root / "config.json").read_text()
        for bad in ("http://example.com/x", "ftp://x", "https://user@host/"):
            with pytest.raises(ValueError):
                e.notices.set_hook(None, bad)
        e.notices.set_hook(e.config["hooks"][0]["id"])
        assert not e.config["hooks"]
    finally:
        await runner.cleanup()


async def test_background_work_waits_for_power_and_cheap_internet(boat):
    e = await boat()
    assert e.in_hours()
    e.power = {"on_battery": True, "level": 12, "metered": False}
    assert e.waits() == "battery" and not e.in_hours()
    e.power = {"on_battery": True, "level": 80, "metered": True}
    assert e.waits() == "metered"
    await e.configure({"pause_metered": False})
    assert e.in_hours()
    e.power = {"on_battery": None, "level": None, "metered": None}
    assert e.in_hours()


def test_uploads_get_narrower_and_recover(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(telegram.time, "monotonic", lambda: now[0])
    t = telegram.TelegramCarrier.__new__(telegram.TelegramCarrier)
    t.width, t._widen_at = telegram.PARALLEL_UPLOADS, 0.0
    t._narrow()
    half = t.width
    assert half == max(telegram.LEAST_WIDTH, telegram.PARALLEL_UPLOADS // 2)
    t._narrow()  # the other pieces of the same burst fail too
    assert t.width == half
    t._pace(0.1)
    assert t.width == half
    for _ in range(50):
        now[0] += telegram.WIDEN_EVERY
        t._pace(0.1)
    assert t.width == telegram.PARALLEL_UPLOADS
    for _ in range(20):
        now[0] += 5
        t._narrow()
    assert t.width == telegram.LEAST_WIDTH


async def test_casting_serves_one_file_to_one_device(boat, monkeypatch):
    from vaultmesh import cast, caster
    e = await boat()
    film, other = await put(e, "/film.mp4", b"0123456789" * 1000), await put(e, "/other.txt", b"no")
    played = []

    async def play(player, url):
        played.append(url)
    monkeypatch.setattr(cast, "play", play)
    monkeypatch.setattr(caster, "_own_address", lambda towards: "127.0.0.1")
    e.caster.players = [{"name": "TV", "control": "http://127.0.0.1:1/control", "service": "x"}]
    await e.caster.play(0, film, "video/mp4")
    url = played[0]
    async with aiohttp.ClientSession() as c:
        async with c.get(url, headers={"Range": "bytes=10-14"}) as r:
            assert r.status == 206 and await r.read() == b"01234" and r.content_type == "video/mp4"
        async with c.get(url.replace(url.split("/")[3], "guess")) as r:
            assert r.status == 404
        async with c.get(url.rsplit("/", 1)[0] + "/../api/list") as r:
            assert r.status == 404
        e.caster.players[0]["control"] = "http://192.0.2.7/control"  # a different device than the one asking
        await e.caster.play(0, other, "text/plain")
        async with c.get(played[1]) as r:
            assert r.status == 404
        await e.caster.stop()
        with pytest.raises(aiohttp.ClientError):
            await c.get(url)
    assert e.caster.now is None


async def test_a_stick_is_recognised_by_what_it_is(boat, tmp_path, monkeypatch):
    e = await boat()
    first, second = tmp_path / "E", tmp_path / "F"
    (first / "Photos").mkdir(parents=True)
    (first / "Photos" / "a.jpg").write_bytes(b"1")
    sticks = [{"id": "aa11", "path": str(first)}]
    monkeypatch.setattr(places, "removable", lambda platform=None: sticks)
    monkeypatch.setattr(backup, "SETTLE", 0)
    b = await e.backups.add_found(str(first / "Photos"))
    assert b["volume"] == "aa11" and b["inside"] == "Photos"
    await e.backups.run()
    assert await read(e, b["to"] + "/a.jpg") == b"1"
    sticks.clear()
    await e.backups.run()
    assert e.backups.rows()[0]["waiting"]
    shutil.move(first, second)
    (second / "Photos" / "b.jpg").write_bytes(b"2")
    sticks.append({"id": "aa11", "path": str(second)})
    e.backups._next = float("inf")
    await e.backups.notice_sticks()
    assert e.backups._next < float("inf")
    await e.backups.run()
    assert await read(e, b["to"] + "/b.jpg") == b"2"


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
async def test_a_repository_as_one_file(boat, tmp_path):
    def git(*args, cwd=tmp_path):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *map(str, args)], cwd=cwd, check=True, capture_output=True, text=True).stdout
    repo = tmp_path / "tool"
    git("init", "-q", repo)
    e = await boat()
    b = await e.backups.add_found(str(repo), git=True)
    await e.backups.run()
    assert "no commits" in e.backups.rows()[0]["problem"]
    (repo / "x.txt").write_text("one")
    git("add", ".", cwd=repo)
    git("commit", "-qm", "first", cwd=repo)
    await e.backups.run()
    n = e.manifest.find(b["to"] + "/tool.bundle")
    (tmp_path / "got.bundle").write_bytes(await read(e, b["to"] + "/tool.bundle"))
    git("clone", "-q", tmp_path / "got.bundle", tmp_path / "again")
    assert git("log", "--format=%s", cwd=tmp_path / "again").strip() == "first"
    await e.backups.run()
    assert e.manifest.by_id(n.id).stamp == n.stamp  # nothing moved, nothing sent
    with pytest.raises(ValueError):
        await e.backups.add_found(str(tmp_path), git=True)


async def test_put_goes_through_the_running_program(boat, tmp_path):
    e = await boat()
    s = Server(e)
    await s.start()
    (e.config.root / "running.json").write_text(json.dumps({"port": s.port, "ticket": s.ticket}))
    f = tmp_path / "a & b.txt"
    f.write_bytes(b"hello")
    try:
        await asyncio.to_thread(runtime.send, e.config.root, f, "/sent & kept.txt")
        assert await read(e, "/sent & kept.txt") == b"hello"
        with pytest.raises(OSError):
            await asyncio.to_thread(runtime.send, e.config.root, f, "/")
    finally:
        await s.stop()


async def test_named_copies_of_the_list_stay(boat):
    e = await boat()
    await e.configure({"list_backups": 2})
    named = e.history.save(label="Before the move")
    for i in range(4):
        e.manifest.mkdir(f"/{i}")
        e.history.save()
    rows = e.history.rows()
    assert len(rows) == 3 and [r["label"] for r in rows if r["label"]] == ["Before the move"]
    await e.history.restore(named)
    assert not e.manifest.find("/3")
    e.history.forget(named)
    assert named not in [r["name"] for r in e.history.rows()]


async def test_looking_for_lost_files_changes_nothing(boat):
    e = await boat()
    await put(e, "/kept.txt", b"1")
    n = await put(e, "/lost.txt", b"22")
    e.manifest.db.execute("DELETE FROM nodes WHERE id=?", (n.id,))
    got = await e.rebuild(only_look=True)
    assert got["count"] == 1 and got["lost"][0]["path"] == "/lost.txt" and got["bytes"] == 2
    assert not e.manifest.find("/lost.txt")
    assert (await e.rebuild())["found"] == 1 and e.manifest.find("/lost.txt")


async def test_traffic_is_counted(boat):
    e = await boat()
    await put(e, "/a", bytes(700_000))
    e.notices.tick()
    e.cache.clear()
    await e.notices.keep_day()
    (day,) = e.manifest.local("traffic").values()
    assert day[0] >= 700_000
    assert threading.active_count() < 200
