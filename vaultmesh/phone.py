"""A door for a phone: the same files over the local network, encrypted, for whoever holds the key from the QR code.

The certificate is made on this computer, so no authority vouches for it. The QR code carries its fingerprint, and the app accepts only
that one. A browser cannot check it and warns; it still works there, at the reader's own judgement."""

import datetime
import hashlib
import ipaddress
import ssl
import time
from pathlib import Path

from aiohttp import web

from . import access
from .lan import _addresses

PORT = 47616
TRIES, REST = 10, 60  # wrong keys from one address before it has to wait


def certificate(folder: Path) -> tuple[Path, Path, str]:
    """Made once. Returns the files and the SHA-256 of the certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    cert, key = folder / "phone.crt", folder / "phone.key"
    if not (cert.exists() and key.exists()):
        k = ec.generate_private_key(ec.SECP256R1())
        name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VaultMesh")]), datetime.datetime.now(datetime.UTC)
        c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key()).serial_number(x509.random_serial_number())
             .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650))
             .add_extension(x509.SubjectAlternativeName([x509.DNSName("vaultmesh.local"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
             .add_extension(x509.BasicConstraints(ca=False, path_length=None), True).sign(k, hashes.SHA256()))
        key.touch(0o600)
        key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    der = x509.load_pem_x509_certificate(cert.read_bytes()).public_bytes(serialization.Encoding.DER)
    return cert, key, hashlib.sha256(der).hexdigest()


class Phone:
    def __init__(self, engine, server):
        self.e, self.s = engine, server
        self.port, self.pin, self.error = 0, "", ""
        self._runner: web.AppRunner | None = None
        self._wrong: dict[str, list[float]] = {}

    async def tend(self) -> None:
        on = self.e.config["phone"]
        if on and not self._runner:
            try:
                await self.start(port=PORT)
                self.error = ""
            except OSError as e:
                self.error = f"The phone connection could not be opened: {e.strerror or e}"
        elif not on and self._runner:
            await self.stop()

    async def start(self, host: str = "0.0.0.0", port: int = PORT) -> int:
        cert, key, self.pin = certificate(self.e.config.root)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        app = web.Application(middlewares=[self._guard], client_max_size=1 << 20)
        for r in self.s.app.router.resources():
            if (path := r.canonical).startswith("/api/") and path != "/api/live":
                for route in r:
                    if route.method in ("GET", "PUT", "POST"):
                        app.router.add_route(route.method, path, route.handler)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            site = web.TCPSite(runner, host, port, ssl_context=ctx)
            await site.start()
        except OSError:
            await runner.cleanup()
            raise
        self._runner, self.port = runner, site._server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        runner, self._runner, self.port = self._runner, None, 0
        if runner:
            await runner.cleanup()

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        now = time.monotonic()
        wrong = [t for t in self._wrong.get(request.remote, []) if t > now - REST]
        if len(wrong) >= TRIES:
            return web.json_response({"error": "Too many wrong keys. Wait a minute."}, status=429)
        key = access.find(self.e.config["api_keys"], request.headers.get("Authorization", ""))
        if key is None or not key.get("phone"):  # keys of programs on this computer stay on this computer
            self._wrong = {k: v for k, v in self._wrong.items() if v and v[-1] > now - REST} | {request.remote: [*wrong, now]}
            self.e.notices.write("key", "refused")
            return web.json_response({"error": "That key is not valid."}, status=401)
        if "Origin" in request.headers:  # an app has none; a page on another site must not use the key
            return web.Response(status=403)
        if not access.allowed(key, request.method, request.path):
            return web.json_response({"error": "That key does not allow this."}, status=403)
        return await self.s._answer(request, handler)

    def link(self, key: str) -> str:
        if not self._runner:
            raise ValueError("Switch the phone connection on first.")
        here = _addresses()
        if not here:
            raise ValueError("This computer is not on a local network.")
        return f"vaultmesh://pair?host={here[0]}&port={self.port}&pin={self.pin}&key={key}"
