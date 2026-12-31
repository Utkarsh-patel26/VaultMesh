"""Opt-in authenticated IPv4 discovery and one piece per TLS-PSK connection."""

import asyncio
import hashlib
import hmac
import os
import secrets
import socket
import ssl
import struct
import time
from contextlib import asynccontextmanager, suppress

LIMIT = 8 << 20


def _mac(secret, body):
    if len(secret) < 32:
        raise ValueError("Use at least 32 random shared bytes")
    return hmac.digest(secret, b"VM LAN 1" + body, "sha256")


def _context(secret, server):
    if not getattr(ssl, "HAS_PSK", False):
        raise RuntimeError("Use Python 3.13 or newer with OpenSSL PSK support")
    key = _mac(secret, b"transfer")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if server:
        ctx.num_tickets = 0
        ctx.set_psk_server_callback(lambda identity: key if identity == "vm1" else b"")
    else:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_psk_client_callback(lambda hint: ("vm1", key))
    return ctx


def _probe(secret):
    body = struct.pack("!Q", int(time.time())) + os.urandom(16)
    return body + _mac(secret, b"find" + body)


class _Responder(asyncio.DatagramProtocol):
    def __init__(self, secret):
        self.secret = secret
        self.seen = {}

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, packet, addr):
        if len(packet) != 56 or not hmac.compare_digest(packet[24:], _mac(self.secret, b"find" + packet[:24])):
            return
        now = time.time()
        stamp = int.from_bytes(packet[:8])
        if abs(now - stamp) > 30 or packet in self.seen:
            return
        self.seen = {p: expiry for p, expiry in self.seen.items() if expiry >= now}
        if len(self.seen) < 1024:
            self.seen[packet] = stamp + 30
            self.transport.sendto(_mac(self.secret, b"found" + packet), addr)


async def discover(secret, address, port, timeout=1):
    loop = asyncio.get_running_loop()
    packet = _probe(secret)
    expected = _mac(secret, b"found" + packet)
    peers = set()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        await loop.sock_sendto(sock, packet, (address, port))
        with suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                while True:
                    reply, peer = await loop.sock_recvfrom(sock, 1024)
                    if hmac.compare_digest(reply, expected):
                        peers.add(peer)
    return sorted(peers)


async def _close(writer):
    writer.close()
    with suppress(OSError, TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), 1)


def free_port(host):
    """A number that is free for TCP and UDP. Windows reserves whole runs of numbers for one of the two, so the next free one
    for TCP, and the hundred after it, can all be refused for UDP."""
    for _ in range(50):
        port = 20000 + secrets.randbelow(27000)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as t, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
                t.bind((host, port))
                u.bind((host, port))
            return port
        except OSError:
            continue
    raise OSError("No free port was found.")


@asynccontextmanager
async def listen(secret, host, port, lookup):
    """lookup(full_sha256_hex) is async and returns stored bytes or None."""
    active = set()

    async def serve(reader, writer):
        task = asyncio.current_task()
        active.add(task)
        try:
            async with asyncio.timeout(8):
                digest = await reader.readexactly(32)
                data = await lookup(digest.hex())
                if data is None or len(data) > LIMIT or hashlib.sha256(data).digest() != digest:
                    writer.write(struct.pack("!I", LIMIT + 1))
                else:
                    writer.write(struct.pack("!I", len(data)) + data)
                await writer.drain()
        except (OSError, EOFError):
            pass
        finally:
            active.discard(task)
            await _close(writer)

    port = port or free_port(host)
    server = await asyncio.start_server(serve, host, port, family=socket.AF_INET, ssl=_context(secret, True),
                                        ssl_handshake_timeout=4)
    try:
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _Responder(secret), local_addr=(host, port), family=socket.AF_INET)
    except OSError:
        server.close()
        raise
    async with server:
        try:
            yield port
        finally:
            transport.close()
            server.close()
            for task in list(active):
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)


async def fetch(secret, peer, digest):
    wanted = bytes.fromhex(digest)
    if len(wanted) != 32:
        raise ValueError("Use a full SHA-256 digest")
    async with asyncio.timeout(10):
        reader, writer = await asyncio.open_connection(*peer, ssl=_context(secret, False),
                                                       server_hostname="", ssl_handshake_timeout=4)
        try:
            # Reject a certificate-based fallback before disclosing even the hash.
            if writer.get_extra_info("ssl_object").getpeercert(binary_form=True):
                raise PermissionError("Expected a pre-shared connection")
            writer.write(wanted)
            await writer.drain()
            size = int.from_bytes(await reader.readexactly(4))
            if size > LIMIT:
                raise FileNotFoundError("Piece unavailable")
            data = await reader.readexactly(size)
            if hashlib.sha256(data).digest() != wanted:
                raise OSError("Piece verification failed")
            return data
        finally:
            await _close(writer)
