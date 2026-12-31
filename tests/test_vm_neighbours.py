import asyncio
import hashlib
import os
import socket
import ssl

import pytest

from vaultmesh import neighbours as n

HOST = "127.0.0.1"
pytestmark = pytest.mark.skipif(not getattr(ssl, "HAS_PSK", False), reason="TLS PSK unavailable")


async def test_transfer():
    value = os.urandom(600000)
    digest = hashlib.sha256(value).hexdigest()
    secret = os.urandom(32)
    wrong = os.urandom(32)
    calls = []

    async def lookup(mark):
        calls.append(mark)
        return value

    async with n.listen(secret, HOST, 0, lookup) as port:
        peer = (HOST, port)
        assert await n.discover(secret, HOST, port, 0.2) == [peer]
        assert not await n.discover(wrong, HOST, port, 0.1)
        with pytest.raises((OSError, EOFError)):
            await n.fetch(wrong, peer, digest)
        assert not calls
        assert await n.fetch(secret, peer, digest) == value
        with pytest.raises(FileNotFoundError):
            await n.fetch(secret, peer, "00" * 32)


async def test_replay():
    secret = os.urandom(32)
    loop = asyncio.get_running_loop()
    async with n.listen(secret, HOST, 0, None) as port:
        packet = n._probe(secret)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            await loop.sock_sendto(sock, packet, (HOST, port))
            assert await asyncio.wait_for(loop.sock_recv(sock, 128), 1)
            await loop.sock_sendto(sock, packet, (HOST, port))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(loop.sock_recv(sock, 128), 0.2)
