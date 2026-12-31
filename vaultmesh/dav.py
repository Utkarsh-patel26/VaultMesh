"""The WebDAV endpoint rclone talks to. Localhost only, bearer token required."""

import hashlib
import hmac
import mimetypes
import uuid
from email.utils import formatdate, parsedate_to_datetime
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET

from aiohttp import web

from .cargo import Locked
from .carrier import Gone
from .engine import Cancelled, Engine
from .manifest import ROOT, ManifestError, Node, content

CAPACITY = 1 << 50  # what Explorer shows as the size of the drive
METHODS = "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, MKCOL, MOVE, COPY, LOCK, UNLOCK"
D = "{DAV:}"
ET.register_namespace("D", "DAV:")


def etag(n: Node) -> str:
    return f'"{hashlib.sha256(repr(content(n)).encode()).hexdigest()[:24]}-{n.size}"' if n.parts else '"empty"'


def status_of(e: Exception) -> int:
    if isinstance(e, ManifestError):
        return e.status
    for kinds, code in (((Locked, Cancelled), 403), (Gone, 410), (ValueError, 400), (OSError, 502)):
        if isinstance(e, kinds):
            return code
    return 500


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """(start, end) half-open, None for the whole file. Raises ValueError when unsatisfiable."""
    if not header or not header.startswith("bytes=") or "," in header or not size:
        return None
    a, _, b = header[6:].partition("-")
    if not (a or b) or (a and not a.isdigit()) or (b and not b.isdigit()):
        return None
    start, end = (max(0, size - int(b)), size) if not a else (int(a), min(int(b) + 1, size) if b else size)
    if start >= size or start >= end:
        raise ValueError
    return start, end


async def send_file(request: web.Request, engine: Engine, node: Node, headers: dict) -> web.StreamResponse:
    headers = {"Accept-Ranges": "bytes", "ETag": etag(node), "Last-Modified": formatdate(node.mtime, usegmt=True),
               "Content-Type": mimetypes.guess_type(node.name)[0] or "application/octet-stream"} | headers
    try:
        span = parse_range(request.headers.get("Range"), node.size)
    except ValueError:
        return web.Response(status=416, headers={"Content-Range": f"bytes */{node.size}"})
    start, end = span or (0, node.size)
    if span:
        headers["Content-Range"] = f"bytes {start}-{end - 1}/{node.size}"
    res = web.StreamResponse(status=206 if span else 200, headers=headers)
    res.content_length = end - start
    if request.method == "HEAD" or start == end:
        await res.prepare(request)
        return res
    data = engine.read(node, start, end)
    try:
        first = await anext(data)  # fail with a proper status before any header is sent
        await res.prepare(request)
        await res.write(first)
        async for chunk in data:
            await res.write(chunk)
    except (ConnectionResetError, ConnectionError):
        pass  # the reader stopped early, which is normal for media players
    finally:
        await data.aclose()
    return res


class Dav:
    def __init__(self, engine: Engine):
        self.e = engine
        self.m = engine.manifest

    async def handle(self, request: web.Request) -> web.StreamResponse:
        given = request.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {self.e.drive.token}".encode()):
            return web.Response(status=401, headers={"WWW-Authenticate": "Bearer"})
        path = "/" + request.match_info["path"].strip("/")
        fn = getattr(self, "do_" + request.method.lower(), None)
        if fn is None:
            return web.Response(status=405, headers={"Allow": METHODS})
        try:
            if request.method in ("DELETE", "MKCOL", "MOVE", "COPY", "PROPPATCH"):
                self.e._check_writable()
            return await fn(request, path)
        except (ManifestError, Locked, Cancelled, Gone, ValueError, OSError) as e:
            headers = {"Connection": "close"} if request.method == "PUT" else {}
            return web.Response(status=status_of(e), text=str(e), headers=headers)

    async def do_options(self, request, path):
        return web.Response(headers={"DAV": "1, 2", "MS-Author-Via": "DAV", "Allow": METHODS})

    def _href(self, path: str, is_dir: bool) -> str:
        return "/dav" + quote(path.rstrip("/")) + ("/" if is_dir else "")

    def _entry(self, out: ET.Element, n: Node, path: str) -> None:
        r = ET.SubElement(out, D + "response")
        ET.SubElement(r, D + "href").text = self._href(path, n.is_dir)
        ps = ET.SubElement(r, D + "propstat")
        prop = ET.SubElement(ps, D + "prop")
        ET.SubElement(ps, D + "status").text = "HTTP/1.1 200 OK"

        def add(name: str, text: str) -> None:
            ET.SubElement(prop, D + name).text = text
        add("displayname", n.name or self.e.config["label"])
        add("getlastmodified", formatdate(n.mtime, usegmt=True))
        kind = ET.SubElement(prop, D + "resourcetype")
        if n.is_dir:
            ET.SubElement(kind, D + "collection")
            if n.id == ROOT:
                used = self.m.stats()["bytes"]
                add("quota-used-bytes", str(used))
                add("quota-available-bytes", str(CAPACITY - used))
        else:
            add("getcontentlength", str(n.size))
            add("getcontenttype", mimetypes.guess_type(n.name)[0] or "application/octet-stream")
            add("getetag", etag(n))

    def _multistatus(self, root: ET.Element) -> web.Response:
        return web.Response(status=207, body=ET.tostring(root, "utf-8", xml_declaration=True),
                            content_type="application/xml", charset="utf-8")

    async def do_propfind(self, request, path):
        await request.read()
        n = self.m.need(path)
        out = ET.Element(D + "multistatus")
        path = self.m.path_of(n)
        self._entry(out, n, path)
        if n.is_dir and request.headers.get("Depth") != "0":
            for c in self.m.children(n.id):
                self._entry(out, c, f"{path.rstrip('/')}/{c.name}")
        return self._multistatus(out)

    async def do_proppatch(self, request, path):
        """Modification times are stored; every other property is accepted and ignored."""
        n = self.m.need(path)
        try:
            body = ET.fromstring(await request.read())
        except ET.ParseError:
            return web.Response(status=400)
        out = ET.Element(D + "multistatus")
        r = ET.SubElement(out, D + "response")
        ET.SubElement(r, D + "href").text = self._href(path, n.is_dir)
        ps = ET.SubElement(r, D + "propstat")
        done = ET.SubElement(ps, D + "prop")
        ET.SubElement(ps, D + "status").text = "HTTP/1.1 200 OK"
        for prop in body.iter(D + "prop"):
            for item in prop:
                ET.SubElement(done, item.tag)
                if item.tag.rpartition("}")[2].lower() in ("lastmodified", "getlastmodified", "win32lastmodifiedtime"):
                    if (when := _when(item.text)) is not None:
                        self.m.touch(path, when)
        return self._multistatus(out)

    async def do_get(self, request, path):
        n = self.m.need(path)
        if n.is_dir:
            return web.Response(text="VaultMesh")
        return await send_file(request, self.e, n, {})

    do_head = do_get

    async def do_put(self, request, path):
        existed = self.m.find(path) is not None
        mtime = _when(request.headers.get("X-OC-Mtime"))
        n = await self.e.receive(path, request.content.iter_any(), request.content_length, mtime)
        headers = {"ETag": etag(n)} | ({"X-OC-Mtime": "accepted"} if mtime is not None else {})
        return web.Response(status=204 if existed else 201, headers=headers)

    async def do_delete(self, request, path):
        self.m.remove(path)
        return web.Response(status=204)

    async def do_mkcol(self, request, path):
        if self.m.find(path):
            return web.Response(status=405)
        self.m.mkdir(path)
        return web.Response(status=201)

    async def _transfer(self, request, path, act):
        dest = unquote(urlsplit(request.headers.get("Destination", "")).path)
        if not dest.startswith("/dav/"):
            return web.Response(status=400, text="Bad Destination")
        dest = dest[4:].rstrip("/")
        there = self.m.find(dest)
        act(path, dest, request.headers.get("Overwrite", "T").upper() != "F")
        return web.Response(status=204 if there else 201)

    async def do_move(self, request, path):
        return await self._transfer(request, path, self.e.move)

    async def do_copy(self, request, path):
        return await self._transfer(request, path, self.m.copy)

    async def do_lock(self, request, path):
        await request.read()
        token = f"opaquelocktoken:{uuid.uuid4()}"
        out = ET.Element(D + "prop")
        lock = ET.SubElement(ET.SubElement(out, D + "lockdiscovery"), D + "activelock")
        ET.SubElement(ET.SubElement(lock, D + "locktype"), D + "write")
        ET.SubElement(ET.SubElement(lock, D + "lockscope"), D + "exclusive")
        ET.SubElement(lock, D + "depth").text = "0"
        ET.SubElement(lock, D + "timeout").text = "Second-3600"
        ET.SubElement(ET.SubElement(lock, D + "locktoken"), D + "href").text = token
        return web.Response(body=ET.tostring(out, "utf-8"), content_type="application/xml", headers={"Lock-Token": f"<{token}>"})

    async def do_unlock(self, request, path):
        return web.Response(status=204)


def _when(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        try:
            return parsedate_to_datetime(text).timestamp()
        except (ValueError, TypeError):
            return None
