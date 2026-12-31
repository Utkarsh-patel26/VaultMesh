"""Computers near each other, and the door for a phone."""

import asyncio
import hashlib
import os
import ssl

import aiohttp
import pytest
from conftest import read, stream

from vaultmesh import lan as lan_module
from vaultmesh.server import Server


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


async def near(boat, tmp_path):
    """Two computers of one owner that know each other."""
    a, b = await boat("left"), await boat("right")
    for e in (a, b):
        e.config.update(lan=True, lan_folder=str(tmp_path / f"in-{e.user['name']}"), lan_name=e.user["name"])
    a.lan._secret()
    await a.exchange()
    await b.pull()
    ports = {}
    for e in (a, b):
        ports[e] = await e.lan.start("127.0.0.1", 0)
    await a.lan.look([("127.0.0.1", ports[b])])
    await b.lan.look([("127.0.0.1", ports[a])])
    return a, b


async def test_pieces_come_from_the_next_computer(boat, tmp_path):
    a, b = await near(boat, tmp_path)
    assert [p["name"] for p in a.lan.view()["peers"]] == ["right"]
    data = os.urandom(1_700_000)
    n = await put(a, "/film.bin", data)
    a.manifest.set_local("offline", [n.id])
    await a.offline_files.tend()
    assert a.offline_files.has(n.parts[0])
    a.cache.clear()
    await a.exchange()
    await b.pull()

    async def far(*_):
        raise AssertionError("asked the internet")
    b.carrier.block = far
    assert await read(b, "/film.bin") == data and b.lan.view()["saved"] >= len(data)
    b.offline = True  # also without internet
    b.cache.clear()
    assert await read(b, "/film.bin") == data
    await a.lan.stop()
    b.cache.clear()
    with pytest.raises((OSError, AssertionError)):
        await read(b, "/film.bin")


async def test_strangers_hear_nothing(boat, tmp_path):
    a, b = await near(boat, tmp_path)
    at = ("127.0.0.1", a.lan.port)
    b.lan._secret = lambda: bytes(32)
    with pytest.raises((OSError, EOFError)):
        await b.lan.ask(at, {"do": "hello"})
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with pytest.raises((OSError, EOFError)):
        r, w = await asyncio.open_connection(*at, ssl=ctx)
        w.write(b'{"do": "hello"}\n')
        assert not await r.read(100)
        raise EOFError
    b.lan.peers.clear()
    await b.lan.look([at])
    assert not b.lan.peers


async def test_text_and_files(boat, tmp_path):
    a, b = await near(boat, tmp_path)
    device = b.manifest.clock.device
    await a.lan.send_text(device, "नमस्ते " * 10_000)
    assert b.lan.received[0]["text"].startswith("नमस्ते") and b.lan.received[0]["from"] == "left"
    data = os.urandom(3_000_000)
    await put(a, "/a b.bin", data)
    for _ in range(2):
        await a.lan.send_file(device, "/a b.bin")
    got = sorted((tmp_path / "in-right").iterdir())
    assert [f.name for f in got] == ["a b 2.bin", "a b.bin"] and all(f.read_bytes() == data for f in got)
    with pytest.raises(ValueError):
        await a.lan.ask(a.lan.peers[device]["at"], {"do": "settings"})
    b.locked = True
    with pytest.raises(ValueError, match="locked"):
        await a.lan.send_text(device, "x")
    b.locked = False


async def test_names_of_files_cannot_leave_the_folder(boat, tmp_path):
    a, b = await near(boat, tmp_path)

    async def body():
        yield b"x"
    await a.lan.ask(a.lan.peers[b.manifest.clock.device]["at"], {"do": "file", "file": "../../evil.txt"}, body(), 1)
    assert not (tmp_path.parent / "evil.txt").exists() and not (tmp_path / "evil.txt").exists()
    assert len(list((tmp_path / "in-right").iterdir())) == 1


async def test_watching_together(boat, tmp_path):
    a, b = await near(boat, tmp_path)
    await put(a, "/film.mp4", b"1234")
    await a.exchange()
    await b.pull()
    a.lan.host("/film.mp4")
    (row,) = await b.lan.parties()
    assert row["path"] == "/film.mp4" and row["name"] == "left"
    assert await b.lan.join(row["device"]) == "/film.mp4"
    assert (await a.lan.follow(100.0, True, "play")) == {"leading": True}
    c = await b.lan.follow(0, False)
    assert c["playing"] and 99.5 < c["seek"] < 102
    await a.lan.follow(100.5, False, "pause")
    c = await b.lan.follow(100.6, True)
    assert not c["playing"] and abs(c["seek"] - 100.5) < 0.01
    a.lan.leave()
    assert await b.lan.follow(100, False) == {"ended": True} and b.lan.party is None


async def test_the_door_for_a_phone(boat, monkeypatch):
    e = await boat()
    s = Server(e)
    await s.start()
    await put(e, "/a.txt", b"hello")
    try:
        assert not s.phone.port  # closed until somebody opens it
        port = await s.phone.start("127.0.0.1", 0)
        e.config.update(phone=True)
        monkeypatch.setattr("vaultmesh.phone._addresses", lambda: ["127.0.0.1"])
        link = (await s.act_phone_pair("My phone"))["link"]
        parts = dict(x.split("=", 1) for x in link.split("?", 1)[1].split("&"))
        pinned = aiohttp.Fingerprint(bytes.fromhex(parts["pin"]))
        base, head = f"https://127.0.0.1:{port}/api", {"Authorization": f"Bearer {parts['key']}"}
        async with aiohttp.ClientSession(headers=head) as c:
            async with c.get(base + "/list?path=/", ssl=pinned) as r:
                assert [x["name"] for x in (await r.json())["rows"]] == ["a.txt"]
            for locked, read_only in ((False, True), (True, False), (False, False)):  # the app shows both
                e.locked = locked
                e.config.update(read_only=read_only)
                async with c.get(base + "/state", ssl=pinned) as r:
                    said = await r.json()
                    assert (said["locked"], said["read_only"]) == (locked, read_only) and "settings" not in said
            async with c.put(base + "/file?path=/Phone/Camera/1.jpg", data=b"jpg", ssl=pinned) as r:
                assert r.status == 200
            async with c.get(base + "/file?path=/a.txt", headers={"Range": "bytes=1-2"}, ssl=pinned) as r:
                assert r.status == 206 and await r.read() == b"el"
            for bad in ("/do/settings", "/do/sign-out", "/do/phone-pair", "/do/make-key"):
                async with c.post(base + bad, json={}, ssl=pinned) as r:
                    assert r.status == 403
            async with c.get(f"https://127.0.0.1:{port}/", ssl=pinned) as r:
                assert r.status == 403
            async with c.get(base + "/list", headers={"Origin": "https://evil.example"}, ssl=pinned) as r:
                assert r.status == 403
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await c.get(base + "/list", ssl=aiohttp.Fingerprint(hashlib.sha256(b"x").digest()))
        local = (await s.act_make_key("program", True))["key"]  # not for the network
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {local}"}) as c:
            codes = [(await c.get(base + "/list", ssl=pinned)).status for _ in range(12)]
        assert codes[0] == 401 and codes[-1] == 429
        assert await read(e, "/Phone/Camera/1.jpg") == b"jpg"
        await s.act_settings(phone=False)
        assert not s.phone.port
        with pytest.raises(ValueError):
            await s.act_phone_pair()
    finally:
        await s.stop()


def test_only_addresses_at_home(monkeypatch):
    monkeypatch.setattr(lan_module.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", (x, 0)) for x in ("192.168.1.5", "8.8.8.8", "127.0.0.1", "169.254.1.1")])
    found = lan_module._addresses()
    assert "192.168.1.5" in found and not {"8.8.8.8", "127.0.0.1", "169.254.1.1"} & set(found)
