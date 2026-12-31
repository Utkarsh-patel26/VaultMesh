"""Playing one file on a television or speaker (DLNA). For as long as it plays, that one file, and nothing else, can be reached
from the local network: under an address with a random word, and only by the device that was chosen."""

import secrets
import socket
import time

from aiohttp import web

from . import cast

HOURS = 8


def _own_address(towards: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((towards, 9))  # sends nothing; the system only chooses the way
        return s.getsockname()[0]


class Caster:
    def __init__(self, engine):
        self.e = engine
        self.players: list[dict] = []
        self.now: dict | None = None
        self._runner: web.AppRunner | None = None

    async def look(self) -> list[str]:
        self.players = await cast.discover()
        return [p["name"] for p in self.players]

    async def play(self, index: int, node, kind: str) -> None:
        if not 0 <= index < len(self.players):
            raise ValueError("That player is gone. Look for players again.")
        from .dav import send_file  # it imports the engine, which imports us
        await self.stop()
        player, word = self.players[index], secrets.token_urlsafe(24)
        host = cast._host(player["control"])
        until = time.monotonic() + HOURS * 3600

        async def serve(request: web.Request):
            fresh = self.e.manifest.by_id(node.id)
            if request.match_info["word"] != word or request.remote != host or time.monotonic() > until:
                raise web.HTTPNotFound
            if self.e.locked or fresh is None or fresh.dead:
                raise web.HTTPForbidden
            return await send_file(request, self.e, fresh, {"Content-Type": kind, "transferMode.dlna.org": "Streaming",
                                                            "contentFeatures.dlna.org": "DLNA.ORG_OP=01;DLNA.ORG_CI=0"})
        app = web.Application()
        app.router.add_get("/{word}/{name}", serve)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self._runner.setup()
        site = web.TCPSite(self._runner, _own_address(host), 0)
        try:
            await site.start()
            here = site._server.sockets[0].getsockname()
            ext = node.name.rpartition(".")[2]
            await cast.play(player, f"http://{here[0]}:{here[1]}/{word}/film.{ext if ext.isalnum() else 'bin'}")
        except BaseException:
            await self.stop()
            raise
        self.now = {"player": player["name"], "path": self.e.manifest.path_of(node)}
        self.e.emit()

    async def stop(self) -> None:
        runner, self._runner, self.now = self._runner, None, None
        if runner:
            await runner.cleanup()
            self.e.emit()
