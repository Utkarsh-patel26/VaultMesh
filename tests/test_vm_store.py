import asyncio
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from vaultmesh.carrier import SNAPSHOT, Gone
from vaultmesh.carrier.dropbox import Dropbox
from vaultmesh.carrier.folder import Folder
from vaultmesh.carrier.google_drive import GoogleDrive
from vaultmesh.carrier.local import LocalCarrier
from vaultmesh.carrier.onedrive import OneDrive
from vaultmesh.carrier.s3 import S3
from vaultmesh.carrier.sftp import SFTP
from vaultmesh.carrier.store import StoreCarrier
from vaultmesh.carrier.webdav import WebDAV
from vaultmesh.sealing import BLOCK


async def stream(data):
    yield data[:3]
    await asyncio.sleep(0)
    yield data[3:]


@pytest.fixture(params=[LocalCarrier, Folder, WebDAV, S3, SFTP, GoogleDrive, OneDrive, Dropbox])
async def storage(request, tmp_path):
    kind = request.param
    state = SimpleNamespace(broken=False)
    files = {}

    async def handle(req):
        key = req.path[1:]
        if req.method == "PUT":
            files[key] = await req.read()
            if state.broken:
                req.transport.close()
            return web.Response(status=201)
        if req.method == "PROPFIND":
            rows = "".join(f"<response><href>/{k}</href></response>" for k in files)
            return web.Response(status=207, text=f'<multistatus xmlns="DAV:">{rows}</multistatus>')
        if key not in files:
            raise web.HTTPNotFound
        if req.method == "DELETE":
            del files[key]
            return web.Response(status=204)
        data = files[key]
        start, end = req.http_range.start, min(req.http_range.stop, len(data))
        if start >= end:
            raise web.HTTPRequestRangeNotSatisfiable
        return web.Response(status=206, body=data[start:end],
                            headers={"Content-Range": f"bytes {start}-{end-1}/{len(data)}"})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    async with aiohttp.ClientSession() as client:
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]

        def make():
            if kind is LocalCarrier:
                return kind(tmp_path)
            if kind is Folder:
                blobs = kind(tmp_path / "blobs")
            elif kind is WebDAV:
                blobs = kind(client, f"http://127.0.0.1:{port}")
            else:
                assert f"127.0.0.1:{port}" in kind.command("example:root", port, "auth")
                blobs = kind(client, port)
            return StoreCarrier(blobs, tmp_path / "catalogue")

        state.make = make
        try:
            yield state
        finally:
            await runner.cleanup()


async def test_protocol(storage):
    a, b = storage.make(), storage.make()
    data = b"x" * BLOCK + b"tail"
    progress = []
    ids = await asyncio.gather(a.put("hold", SNAPSHOT, "a", None, stream(data), progress.append),
                               b.put("hold", "x", "b", len(data), stream(data)))
    assert len(set(ids)) == 2 and progress[-1] == len(data)
    assert await b.block("hold", ids[0], 0) == data[:BLOCK]
    assert await b.block("hold", ids[0], 1) == b"tail"
    assert await b.block("hold", ids[0], 2) == b""
    assert await a.snapshots(0) == ids[:1]
    assert await a.exists("hold", ids) == set(ids)
    chat = await a.create("new")
    await b.rename(chat, "changed")
    assert any(c.title == "changed" for c in await a.chats())
    copy, missing = await a.forward("hold", [ids[0], 987], chat)
    assert missing is None and await b.block(chat, copy, 1) == b"tail"
    assert [m.caption async for m in b.media(chat, 0)] == ["a"]
    await a.delete("hold", ids)
    with pytest.raises(Gone):
        await b.block("hold", ids[1], 0)
    assert await storage.make().put("hold", "zero", "", 0, stream(b"")) > max(ids)
    assert await a.devices()
    await a.pin(1)
    with pytest.raises(ValueError):
        await a.end_device("0")
    await a.close()


async def test_failure(storage):
    a = storage.make()

    async def broken():
        yield b"half"
        raise ConnectionError

    for source in [broken(), stream(b"half")]:
        with pytest.raises(OSError):
            await a.put("me", "x", "", 8, source)
    assert not [m async for m in a.media("me", 0)]
    if isinstance(a, StoreCarrier):
        assert not await a.blobs.list()


async def test_cancel(storage):
    a = storage.make()
    started = asyncio.Event()

    async def stalled():
        yield b"half"
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(a.put("me", "x", "", None, stalled()))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not [m async for m in a.media("me", 0)]
    if isinstance(a, StoreCarrier):
        assert not await a.blobs.list()


async def test_delayed_and_disconnect(storage):
    a = storage.make()
    if isinstance(a, LocalCarrier):
        pytest.skip("Existing demo carrier serializes captions directly")
    if isinstance(a.blobs, WebDAV):
        storage.broken = True
        with pytest.raises(OSError):
            await a.put("me", "x", "", None, stream(b"abc"))
        storage.broken = False
        assert not await a.blobs.list()
    seen = []

    async def source():
        yield b"chunk"
        seen.append("done")

    await a.put("me", "x", lambda: seen[0], None, source())
    assert [m.caption async for m in a.media("me", 0)] == ["done"]
