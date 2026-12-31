"""Computers of the same owner on one local network: fetching stored pieces from each other instead of the internet, sending text
and files, and watching together. Off until switched on.

Who belongs together is proved with a secret that travels in the shared file list, so only computers signed in to the same drive know
it. It starts a TLS 1.3 connection with a pre-shared key (`neighbours.py`), so nothing is said to anyone else, not even names. Pieces
are passed on as they are stored: sealed ones stay sealed. A computer only ever gives what it keeps offline or has in its cache.

A request is one line of JSON, then its bytes if it has any; so is the answer."""

import asyncio
import json
import platform
import secrets
import socket
import time
from contextlib import suppress

from . import neighbours
from .cargo import Locked
from .manifest import safe_name
from .party import Party
from .sealing import BLOCK

PORT = 47615
LINE = 1 << 20
FORGET = 300           # seconds without an answer until a computer leaves the list
LOOK_EVERY = 60
QUICK = 3              # seconds a neighbour has to answer before the internet is asked


def _addresses() -> list[str]:
    """Our own addresses on networks at home. Never a public one."""
    import ipaddress
    found = set()
    with suppress(OSError):
        found |= {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    with suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # sends nothing; the system only chooses the way
        found.add(s.getsockname()[0])
    return sorted(a for a in found if (ip := ipaddress.ip_address(a)).is_private and not ip.is_loopback and not ip.is_link_local)


class Lan:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest
        self.peers: dict[str, dict] = {}   # device -> {name, at: (host, port), seen}
        self.error = ""
        self.received: list[dict] = []     # texts that arrived, newest last
        self.party: Party | None = None
        self.film: dict | None = None      # what the party watches: {id, leader}
        self._server = self._udp = None
        self._bound = ()
        self._saved = 0

    # ------------------------------------------------------------ switching on and off

    def _secret(self) -> bytes:
        if (have := self.m.shared("lan")) is None:
            self.m.share("lan", have := secrets.token_hex(32))
        return bytes.fromhex(have)

    async def tend(self) -> None:
        on = self.e.config["lan"] and not self.e.locked
        if not on:
            await self.stop()
            return
        now = (_addresses(), self._secret())
        if self._server is None or self._bound != now:
            await self.stop()
            try:
                await self.start()
                self._bound, self.error = now, ""
            except OSError as e:
                self.error = f"The local network could not be used: {e.strerror or e}"
                return
        await self.look()

    async def start(self, host: str = "0.0.0.0", port: int = PORT) -> int:
        secret, port = self._secret(), port or neighbours.free_port(host)
        self._server = await asyncio.start_server(self._serve, host, port, family=socket.AF_INET, ssl=neighbours._context(secret, True),
                                                  ssl_handshake_timeout=4, limit=LINE)
        self.port = port
        try:
            self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: neighbours._Responder(secret), local_addr=(host, self.port))
        except OSError:
            await self.stop()
            raise
        return self.port

    async def stop(self) -> None:
        server, self._server, self._bound = self._server, None, ()
        if self._udp:
            self._udp.close()
            self._udp = None
        if server:
            server.close()
        self.peers.clear()

    async def look(self, addresses: list[tuple[str, int]] | None = None) -> None:
        """Ask the network who is there, then ask each for its name."""
        secret, found = self._secret(), set()
        for host, port in addresses or [("255.255.255.255", PORT)]:
            with suppress(OSError):
                found |= set(await neighbours.discover(secret, host, port, 1))
        for at in found:
            with suppress(OSError, EOFError, TimeoutError, ValueError):
                who, _ = await self.ask(at, {"do": "hello"})
                if who["device"] != self.m.clock.device:
                    self.peers[who["device"]] = {"name": str(who["name"])[:60], "at": at, "seen": time.monotonic()}
        self.peers = {k: p for k, p in self.peers.items() if p["seen"] > time.monotonic() - FORGET}
        self.e.emit()

    # ------------------------------------------------------------ the wire

    async def ask(self, at: tuple[str, int], what: dict, body=None, size: int = 0, timeout: float = 15) -> tuple[dict, bytes]:
        async with asyncio.timeout(timeout):
            r, w = await asyncio.open_connection(*at, ssl=neighbours._context(self._secret(), False), server_hostname="",
                                                 ssl_handshake_timeout=4, limit=LINE)
            try:
                if w.get_extra_info("ssl_object").getpeercert(binary_form=True):
                    raise PermissionError("That is not one of your computers.")
                w.write(json.dumps(what | {"size": size}).encode() + b"\n")
                if body is not None:
                    async for c in body:
                        w.write(c)
                        await w.drain()
                await w.drain()
                answer = json.loads(await r.readuntil(b"\n"))
                if "error" in answer:
                    raise ValueError(str(answer["error"]))
                n = answer.get("size", 0)
                if not 0 <= n <= BLOCK:
                    raise OSError("That computer sent something unexpected.")
                return answer, await r.readexactly(n)
            finally:
                await neighbours._close(w)

    async def _serve(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(20):
                q = json.loads(await r.readuntil(b"\n"))
            try:
                answer, data = await self._answer(q, r)
            except (ValueError, OSError, Locked, KeyError, TypeError) as e:
                answer, data = {"error": str(e) or "That did not work."}, b""
            w.write(json.dumps(answer | ({"size": len(data)} if data else {})).encode() + b"\n" + data)
            await w.drain()
        except (OSError, EOFError, ValueError, asyncio.LimitOverrunError):
            pass
        finally:
            await neighbours._close(w)

    async def _answer(self, q: dict, r: asyncio.StreamReader) -> tuple[dict, bytes]:
        do = q.get("do")
        if do == "hello":
            return {"device": self.m.clock.device, "name": self.e.config["lan_name"] or platform.node() or "Computer"}, b""
        if self.e.locked:
            raise ValueError("That computer is locked.")
        if do == "block":
            data = await self.e.cargo.kept(str(q["c"]), int(q["m"]), int(q["i"]))
            return ({"has": data is not None}, data or b"")
        if do == "text":
            text = str(q["text"])[:100_000]
            self.received = [*self.received, {"id": secrets.token_hex(4), "from": str(q.get("name", ""))[:60], "text": text, "at": time.time()}][-20:]
            self.e.emit()
            return {}, b""
        if do == "file":
            return await self._take(q, r), b""
        if do in ("watch", "probe", "state"):
            return self._watched(do, q), b""
        raise ValueError("This computer does not know that request. Update VaultMesh on both.")

    # ------------------------------------------------------------ pieces from a neighbour

    async def block(self, part: dict, index: int) -> bytes | None:
        """A stored block from another computer here, or nothing. Sealed ones are proved by their seal; the others are
        believed, because only the owner's computers can answer."""
        ref, now = (part["c"], part["m"]), time.monotonic()
        for p in sorted(self.peers.values(), key=lambda p: -p["seen"])[:3]:
            lacks = p.setdefault("lacks", {})
            if p.get("rest", 0) > now or lacks.get(ref, 0) > now:
                continue
            try:
                answer, data = await self.ask(p["at"], {"do": "block", "c": part["c"], "m": part["m"], "i": index}, timeout=QUICK)
                if answer.get("has") and data:
                    self._saved += len(data)
                    return data
                if len(lacks) > 2000:
                    lacks.clear()
                lacks[ref] = now + 60
            except (OSError, EOFError, TimeoutError, ValueError):
                p["rest"] = time.monotonic() + 30
        return None

    # ------------------------------------------------------------ text and files

    def _peer(self, device: str) -> tuple[str, int]:
        if device not in self.peers:
            raise ValueError("That computer is not on this network right now.")
        return self.peers[device]["at"]

    async def send_text(self, device: str, text: str) -> None:
        if not text or len(text) > 100_000:
            raise ValueError("Send between 1 and 100,000 characters.")
        await self.ask(self._peer(device), {"do": "text", "text": text, "name": self.e.config["lan_name"] or platform.node()})

    async def send_file(self, device: str, path: str) -> None:
        """A file of the drive, straight to the other computer's Downloads folder."""
        node = self.m.need(path)
        if node.is_dir:
            raise ValueError("Send one file at a time.")
        from .engine import Transfer
        t = Transfer(path, "lan", node.size)
        self.e.transfers[t.id] = t

        async def body():
            async for c in self.e.cargo.fetch(node.parts, 0, node.size):
                await self.e.gate(t)
                yield c
                t.done += len(c)
                self.e.emit()
        t.task = asyncio.create_task(self.ask(self._peer(device), {"do": "file", "file": node.name}, body(), node.size, timeout=86400))
        try:
            await t.task
        except asyncio.CancelledError:
            raise OSError("Sending was cancelled.") from None
        finally:
            self.e.transfers.pop(t.id, None)
            self.e.emit()

    async def _take(self, q: dict, r: asyncio.StreamReader) -> dict:
        import shutil
        from pathlib import Path
        size, folder = int(q["size"]), Path(self.e.config["lan_folder"] or Path.home() / "Downloads")
        folder.mkdir(parents=True, exist_ok=True)
        if size < 0 or shutil.disk_usage(folder).free < size + (1 << 30):
            raise ValueError("There is not enough free space on that computer.")
        name = safe_name(str(q["file"]))
        tmp = folder / f"{name}.{secrets.token_hex(3)}.part"
        try:
            with open(tmp, "xb") as f:
                while size:
                    data = await asyncio.wait_for(r.read(min(size, 1 << 20)), 60)
                    if not data:
                        raise OSError("The connection ended before the file was complete.")
                    await asyncio.to_thread(f.write, data)
                    size -= len(data)
            to, i = folder / name, 2
            while to.exists():
                to, i = folder / f"{Path(name).stem} {i}{Path(name).suffix}", i + 1
            tmp.rename(to)
        finally:
            tmp.unlink(missing_ok=True)
        self.e.log(f"{to.name} arrived from another computer and is in {folder}.")
        self.received = [*self.received, {"id": secrets.token_hex(4), "from": "", "file": str(to), "text": "", "at": time.time()}][-20:]
        self.e.emit()
        return {}

    # ------------------------------------------------------------ watching together

    def host(self, path: str) -> None:
        """This computer leads: others follow its play, pause and seek."""
        node = self.m.need(path)
        me = self.m.clock.device
        self.party = Party(me, me, time.time, epoch=time.time_ns())
        self.film = {"id": node.id, "leader": me}
        self.e.emit()

    def leave(self) -> None:
        self.party = self.film = None
        self.e.emit()

    def _watched(self, do: str, q: dict) -> dict:
        """What a leader answers to those who follow."""
        if not self.party or self.film["leader"] != self.m.clock.device:
            return {"none": True}
        if do == "probe":
            return self.party.reply(q["probe"])
        return {"film": self.film["id"], "epoch": self.party.epoch, "state": self.party.command()}

    async def parties(self) -> list[dict]:
        out = []
        for device, p in list(self.peers.items()):
            with suppress(OSError, EOFError, TimeoutError, ValueError):
                a, _ = await self.ask(p["at"], {"do": "watch"}, timeout=QUICK)
                if "film" in a and (n := self.m.by_id(a["film"])) and not n.dead:
                    out.append({"device": device, "name": p["name"], "path": self.m.path_of(n)})
        return out

    async def join(self, device: str) -> str:
        a, _ = await self.ask(self._peer(device), {"do": "watch"})
        n = self.m.by_id(a.get("film", ""))
        if n is None or n.dead:
            raise ValueError("Nobody is watching there, or the film is not on this drive yet.")
        self.party = Party(self.m.clock.device, device, time.time, epoch=a["epoch"])
        self.film = {"id": n.id, "leader": device}
        self.party.receive(device, a["state"])
        for _ in range(3):
            await self._measure(device)
        return self.m.path_of(n)

    async def _measure(self, device: str) -> None:
        reply, _ = await self.ask(self._peer(device), {"do": "probe", "probe": self.party.probe()}, timeout=QUICK)
        if "none" not in reply:
            self.party.measure(device, reply)

    async def follow(self, at: float, playing: bool, action: str = "") -> dict:
        """The player asks this about once a second, and says where it is. A leader is told nothing back."""
        if not self.party:
            raise ValueError("Nobody is watching together.")
        me, leader = self.m.clock.device, self.film["leader"]
        if leader == me:
            if action in ("play", "pause", "seek"):
                self.party.command(action, at)
            elif abs(self.party.target() - at) > 0.3:  # its own player waited for data
                self.party.command("play" if playing else "pause", at)
            return {"leading": True}
        a, _ = await self.ask(self._peer(leader), {"do": "state"}, timeout=QUICK)
        if a.get("film") != self.film["id"] or a.get("epoch") != self.party.epoch:
            self.leave()
            return {"ended": True}
        self.party.receive(leader, a["state"])
        await self._measure(leader)
        return self.party.correction(at)

    def view(self) -> dict:
        return {"on": self._server is not None, "error": self.error, "saved": self._saved, "received": self.received[::-1],
                "film": self.film and self.film | {"mine": self.film["leader"] == self.m.clock.device},
                "peers": [{"device": d, "name": p["name"]} for d, p in self.peers.items()]}


