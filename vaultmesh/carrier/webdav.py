"""A pre-created collection and a caller-owned authenticated aiohttp client."""

from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import aiohttp


class WebDAV:
    def __init__(self, client, url):
        parsed = urlsplit(url)
        if parsed.username or parsed.query or parsed.fragment or not parsed.hostname:
            raise ValueError("Supply the collection URL without credentials")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"):
            raise ValueError("Use HTTPS or loopback")
        self.client = client
        self.url = url.rstrip("/") + "/"

    async def _request(self, method, name="", *, offset=0, length=0, **kwargs):
        kwargs["headers"] = kwargs.get("headers", {}) | {"Accept-Encoding": "identity"}  # rclone compresses listings otherwise
        try:
            async with self.client.request(method, self.url + name, allow_redirects=False,
                                           auto_decompress=False, **kwargs) as response:
                if response.status == 404 and name:
                    if method == "DELETE":
                        return
                    raise FileNotFoundError
                if method == "GET" and response.status == 416:
                    return b""
                if not 200 <= response.status < 300:
                    raise OSError(f"WebDAV {method} failed ({response.status})")
                if method == "GET":
                    if response.status == 206:
                        if not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                            raise OSError("Wrong byte range")
                    elif offset:
                        raise OSError("Configure a server with byte ranges")
                    try:
                        return await response.content.readexactly(length)
                    except EOFError as exc:
                        return exc.partial
                if method == "PROPFIND":
                    return await response.read()
        except (aiohttp.ClientError, TimeoutError):
            raise OSError("Check the storage connection and retry") from None

    async def write(self, name, chunks):
        await self._request("PUT", name, data=chunks)

    async def read(self, name, offset, length):
        return await self._request("GET", name, offset=offset, length=length,
                                   headers={"Range": f"bytes={offset}-{offset + length - 1}"})

    async def delete(self, name):
        await self._request("DELETE", name)

    async def list(self):
        xml = await self._request("PROPFIND", headers={"Depth": "1"})
        root = ElementTree.fromstring(xml)
        if root.tag != "{DAV:}multistatus":
            raise OSError("Invalid WebDAV listing")
        return {unquote(urlsplit(h.text).path.split("/")[-1])
                for h in root.findall("{DAV:}response/{DAV:}href") if h.text and not h.text.endswith("/")}


class RcloneRemote(WebDAV):
    """Use an independently managed, authenticated rclone bridge."""

    backend = ""

    @classmethod
    def command(cls, remote, port, htpasswd):
        if not 1024 <= port <= 65535 or ":" not in remote or remote.startswith(("-", ":")):
            raise ValueError("Use a named remote and a nonprivileged port")
        return ["rclone", "serve", "webdav", remote, "--addr", f"127.0.0.1:{port}",
                "--htpasswd", str(htpasswd)]

    def __init__(self, client, port):
        super().__init__(client, f"http://127.0.0.1:{port}/")
