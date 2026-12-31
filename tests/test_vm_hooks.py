import asyncio
import hmac
import os

import pytest
from aiohttp import web

from vaultmesh.hooks import send


async def test_signed():
    calls = []
    material = os.urandom(32)

    async def receive(req):
        body = await req.read()
        assert req.headers["X-VaultMesh-Signature"] == "sha256=" + hmac.digest(material, body, "sha256").hex()
        calls.append(body)
        return web.Response(status=503 if len(calls) == 1 else 204)

    app = web.Application()
    app.router.add_post("/", receive)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        hook = dict(url=f"http://127.0.0.1:{runner.addresses[0][1]}/", secret=lambda: material)
        event = dict(event="upload", path="private.txt", extra={"name": "other.txt"})
        assert await send(event, [hook, hook | {"names": True}], lambda n: asyncio.sleep(0)) == [True, True]
        assert calls[0] == calls[1] and b"private" not in calls[0]
        assert b"private" in calls[2] and b"other" not in calls[2]
    finally:
        await runner.cleanup()


async def test_reject():
    with pytest.raises(ValueError):
        await send({}, [{"url": "http://example.org"}])
