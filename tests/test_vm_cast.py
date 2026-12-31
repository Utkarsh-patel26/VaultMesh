from xml.etree import ElementTree as ET

import pytest
from aiohttp import web

from vaultmesh import cast


async def test_player(monkeypatch):
    calls = []

    async def info(req):
        return web.Response(text="""<root xmlns="urn:schemas-upnp-org:device-1-0"><device>
        <friendlyName>Den</friendlyName><serviceList><service>
        <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
        <controlURL>/control</controlURL></service></serviceList></device></root>""")

    async def control(req):
        body = ET.fromstring(await req.read())
        calls.append((req.headers["SOAPACTION"].split("#")[1].rstrip('"'), body.findtext(".//CurrentURI")))
        return web.Response(text="<ok/>")

    app = web.Application()
    app.router.add_get("/description", info)
    app.router.add_post("/control", control)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        async def responses(timeout):
            url = f"http://127.0.0.1:{runner.addresses[0][1]}/description"
            for _ in range(2):
                yield f"HTTP/1.1 200 OK\r\nLOCATION: {url}\r\n\r\n".encode(), "127.0.0.1"

        monkeypatch.setattr(cast, "_responses", responses)
        player, = await cast.discover()
        assert player["name"] == "Den"
        film = "http://192.168.1.2/movie?a=1&b=2"
        await cast.play(player, film)
        assert calls == [("SetAVTransportURI", film), ("Play", None)]
    finally:
        await runner.cleanup()


async def test_invalid():
    with pytest.raises(ValueError):
        await cast.describe("http://127.0.0.1/device", "192.168.1.1")
    with pytest.raises(ValueError):
        await cast.play({}, "file:///secret")
