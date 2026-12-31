import asyncio

import aiohttp
import pytest
from conftest import read, stream, until

from vaultmesh.server import Server

PROPFIND = {"Depth": "1"}


@pytest.fixture
async def srv(boat):
    e = await boat()
    s = Server(e)
    await s.start()
    s.base = f"http://127.0.0.1:{s.port}"
    yield s
    await s.stop()


@pytest.fixture
async def dav(srv):
    async with aiohttp.ClientSession(srv.base, headers={"Authorization": f"Bearer {srv.e.drive.token}"}) as c:
        yield c


@pytest.fixture
async def ui(srv):
    async with aiohttp.ClientSession(srv.base, cookie_jar=aiohttp.CookieJar(unsafe=True)) as c:
        assert (await c.get(f"/?ticket={srv.ticket}", allow_redirects=False)).status == 302
        yield c


async def test_strangers_are_turned_away(srv):
    async with aiohttp.ClientSession(srv.base) as c:
        assert (await c.request("PROPFIND", "/dav/")).status == 401
        assert (await c.get("/api/list")).status == 401
        assert (await c.get("/?ticket=nope")).status == 401
        assert (await c.get("/", headers={"Host": "evil.example"})).status == 421
        cookie = {"Cookie": f"vaultmesh_{srv.port}={srv.ticket}"}
        assert (await c.get("/api/list", headers=cookie)).status == 200
        assert (await c.get("/api/list", headers=cookie | {"Origin": "http://evil.example"})).status == 403


async def test_dav_round_trip(srv, dav):
    e = srv.e
    assert (await dav.request("MKCOL", "/dav/D%20%26%20d")).status == 201
    assert (await dav.request("MKCOL", "/dav/no/where")).status == 409
    r = await dav.put("/dav/D%20%26%20d/%C3%A9.txt", data=b"0123456789", headers={"X-OC-Mtime": "1700000000"})
    assert r.status == 201 and r.headers["X-OC-Mtime"] == "accepted"
    assert e.manifest.need("/D & d/é.txt").mtime == 1700000000
    r = await dav.request("PROPFIND", "/dav/D%20%26%20d", headers=PROPFIND)
    body = await r.text()
    assert r.status == 207 and "/dav/D%20%26%20d/%C3%A9.txt" in body and "<D:getcontentlength>10<" in body
    f = "/dav/D%20%26%20d/%C3%A9.txt"
    for rng, want in (("bytes=2-4", b"234"), ("bytes=-3", b"789"), ("bytes=8-", b"89"), ("bytes=5-500", b"56789")):
        r = await dav.get(f, headers={"Range": rng})
        assert r.status == 206 and await r.read() == want
    assert (await dav.get(f, headers={"Range": "bytes=10-"})).status == 416
    r = await dav.head(f)
    assert r.headers["Content-Length"] == "10"
    move = {"Destination": f"{srv.base}/dav/z.txt"}
    assert (await dav.request("COPY", f, headers=move)).status == 201
    assert (await dav.request("MOVE", f, headers=move | {"Overwrite": "F"})).status == 412
    assert (await dav.request("MOVE", f, headers=move)).status == 204
    assert (await dav.delete("/dav/z.txt")).status == 204
    assert (await dav.get("/dav/z.txt")).status == 404
    assert (await dav.request("LOCK", "/dav/new")).headers["Lock-Token"]


async def test_dav_chunked_upload_and_dropped_client(srv, dav):
    assert (await dav.put("/dav/deep/er/c.bin", data=stream(b"abc" * 100000))).status == 201
    assert await read(srv.e, "/deep/er/c.bin") == b"abc" * 100000
    r, w = await asyncio.open_connection("127.0.0.1", srv.port)
    w.write(f"PUT /dav/cut HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\nAuthorization: Bearer {srv.e.drive.token}\r\n"
            "Content-Length: 9000000\r\n\r\n".encode() + b"x" * 2_000_000)
    await w.drain()
    await asyncio.sleep(0.2)
    w.close()
    for _ in range(100):
        if any(t.state == "failed" for t in srv.e.transfers.values()):
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("the dropped upload was not noticed")
    assert srv.e.manifest.find("/cut") is None


async def test_locked_vault_blocks_every_write(srv, dav):
    await dav.put("/dav/a", data=b"a")
    srv.e.locked = True
    for method in ("PUT", "DELETE", "MKCOL", "MOVE", "COPY"):
        r = await dav.request(method, "/dav/a", data=b"b", headers={"Destination": f"{srv.base}/dav/b"})
        assert r.status == 403, method
    srv.e.locked = False


async def test_api_files(srv, ui):
    async def do(action, **kw):
        r = await ui.post(f"/api/do/{action}", json=kw)
        return r.status, await r.json()
    assert (await do("mkdir", path="/n"))[0] == 200
    assert (await do("mkdir", path="/n")) == (412, {"error": "/n already exists."})
    r = await ui.put("/api/file", params={"path": "/n/page.html"}, data=b"<script>1</script>")
    assert r.status == 200
    await ui.put("/api/file", params={"path": "/n/page.html", "keep": "1"}, data=b"second")
    rows = (await (await ui.get("/api/list", params={"path": "/n"})).json())["rows"]
    assert [x["name"] for x in rows] == ["page (2).html", "page.html"]
    r = await ui.get("/api/file", params={"path": "/n/page.html"})
    assert r.headers["Content-Disposition"].startswith("attachment") and "sandbox" in r.headers["Content-Security-Policy"]
    assert (await do("delete", paths=["/n/page.html"]))[0] == 200
    trash = (await (await ui.get("/api/list", params={"trash": ""})).json())["rows"]
    assert (await do("restore", id=trash[0]["id"]))[1] == {"path": "/n/page.html"}
    found = (await (await ui.get("/api/list", params={"q": "PAGE"})).json())["rows"]
    assert len(found) == 2
    assert (await ui.post("/api/do/no-such-thing", json={})).status == 404
    assert (await do("settings", nonsense=1))[0] == 400
    assert (await do("mkdir"))[0] == 500
    chats = await (await ui.get("/api/chats")).json()
    assert chats[0]["chat"] == "me"


async def test_live_state(srv, ui):
    async with ui.ws_connect("/api/live") as ws:
        first = await ws.receive_json(timeout=5)
        assert first["status"] == "ready"
        assert not any(s in str(first) for s in ("api_hash", "master_key", srv.ticket, srv.e.drive.token))
        srv.e.log("ping")
        while True:
            if (await ws.receive_json(timeout=5))["log"][-1]["text"] == "ping":
                break


async def test_a_file_can_arrive_in_pieces(srv, ui):
    data = bytes(range(256)) * 12_000
    step = 1_000_000

    async def send(key, at, name="big.bin", size=3_072_000, body=None):
        q = {"path": f"/{name}", "id": key, "at": at, "size": size, "keep": 1, "mtime": 1700000000}
        return await ui.put("/api/file", params=q, data=data[at:at + step] if body is None else body)

    for at in range(0, len(data), step):
        assert srv.e.manifest.find("/big.bin") is None  # visible only when complete
        r = await send("a", at)
        assert r.status == 200
    assert (await r.json())["size"] == len(data)
    assert await read(srv.e, "/big.bin") == data and srv.e.manifest.need("/big.bin").mtime == 1700000000
    assert (await send("empty", 0, "empty.txt", 0, b"")).status == 200 and srv.e.manifest.need("/empty.txt").size == 0

    assert (await send("b", 0, "gap.bin")).status == 200
    assert (await send("b", 2 * step, "gap.bin")).status == 400  # a piece went missing
    assert (await send("c", step, "late.bin")).status == 400  # never started
    assert (await send("d", 0, "long.bin", 10)).status == 400  # more than was announced
    assert not [n for n in ("/gap.bin", "/late.bin", "/long.bin") if srv.e.manifest.find(n)]


async def test_a_window_that_vanishes_ends_its_upload(srv, ui, monkeypatch):
    monkeypatch.setattr("vaultmesh.server.Inbox.IDLE", 0.2)
    r = await ui.put("/api/file", params={"path": "/half.bin", "id": "x", "at": 0, "size": 5000}, data=b"1" * 1000)
    assert r.status == 200
    await asyncio.sleep(0.5)
    assert [t.state for t in srv.e.transfers.values()] == ["failed"] and srv.e.manifest.find("/half.bin") is None
    r = await ui.put("/api/file", params={"path": "/half.bin", "id": "x", "at": 1000, "size": 5000}, data=b"1" * 1000)
    assert r.status >= 400 and "stopped sending" in (await r.json())["error"]
    assert not srv._inboxes


async def test_equal_names_arriving_together_are_all_kept(srv, ui):
    put, together = srv.e.carrier.put, asyncio.Event()

    async def slow(*a, **k):
        await together.wait()
        return await put(*a, **k)
    srv.e.carrier.put = slow

    async def send(path, text):
        async with ui.put(f"{srv.base}/api/file?path={path}&keep=1", data=text) as r:
            assert r.status == 200
    jobs = [asyncio.create_task(send(p, t)) for p, t in
            (("/a.txt", b"one"), ("/A.txt", b"two"), ("/a.txt", b"three"), ("/new/b.txt", b"four"), ("/new/b.txt", b"five"))]
    await until(lambda: len(srv.e.transfers) == 5)
    together.set()
    await asyncio.gather(*jobs)
    m = srv.e.manifest
    assert sorted(m.path_of(n).lower() for n in m.files()) == ["/a (2).txt", "/a (3).txt", "/a.txt", "/new/b (2).txt", "/new/b.txt"]
    assert not m.trash() and not srv._arriving
