"""One localhost server: the interface at /, its API at /api, and WebDAV at /dav."""

import asyncio
import base64
import hmac
import io
import re
import secrets
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from aiohttp import WSMsgType, web

from . import (
    access,
    clipboard,
    comics,
    documents,
    metrics,
    providers,
    query,
    report,
    retention,
    sorter,
    tools,
)
from .backup import suggested
from .cargo import Locked
from .carrier import Gone
from .dav import Dav, send_file, status_of
from .engine import Cancelled, Engine
from .manifest import ManifestError, Node, fold, split_ext
from .notices import AUDITED
from .phone import Phone
from .reader import StoredFile

WEB = Path(__file__).parent / "web"
# Shown inside the app. Anything else (HTML, SVG, ...) is only ever downloaded: it could carry scripts.
INLINE = re.compile(r"^(image/(?!svg)|video/|audio/|text/plain|application/pdf)")
CLIPBOARD_SECONDS = 60
CSP = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self'; frame-src 'self'; "
       "connect-src 'self' ws://127.0.0.1:*; object-src 'none'; base-uri 'none'; frame-ancestors 'self'")


class Inbox:
    """One upload arriving as several requests. WebView2 holds each whole request body in memory, many times
    over, so the page must never send a large file as a single one."""

    IDLE = 90  # seconds without a new piece before the upload is given up

    def __init__(self, size: int):
        self.size, self.got = size, 0
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(8)
        self.task: asyncio.Task | None = None

    async def source(self):
        left = self.size
        while left > 0:
            try:
                chunk = await asyncio.wait_for(self._queue.get(), self.IDLE)
            except TimeoutError:
                raise OSError("The window stopped sending this file. Upload it again.") from None
            left -= len(chunk)
            yield chunk

    async def put(self, chunk: bytes) -> None:
        """Waits while Telegram is slower than the page; raises what the upload raised if it has ended."""
        if self.got + len(chunk) > self.size:
            raise ValueError("The file changed while it was being uploaded.")
        self.got += len(chunk)
        putting = asyncio.ensure_future(self._queue.put(chunk))
        try:
            await asyncio.wait({putting, self.task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            putting.cancel()
        if self.task.done() and self.got < self.size:
            await self.task
            raise ValueError("This upload has already ended.")


class Server:
    def __init__(self, engine: Engine):
        self.e, self.m = engine, engine.manifest
        self.ticket = secrets.token_urlsafe(32)
        self._arriving: set[str] = set()  # names given to uploads that are not in the list yet
        self._inboxes: dict[str, Inbox] = {}
        self.on_show = lambda: None
        self.on_quit = None
        self.on_pick_folder = None
        dav = Dav(engine)
        app = web.Application(middlewares=[self._guard], client_max_size=1 << 20)
        app.router.add_route("*", "/dav", self._bare_dav(dav))
        app.router.add_route("*", "/dav/{path:.*}", dav.handle)
        app.router.add_get("/", self.index)
        app.router.add_get("/api/live", self.live)
        app.router.add_get("/api/stores", self.stores)
        app.router.add_get("/api/frames", self.frames)
        app.router.add_get("/api/sound", self.sound)
        app.router.add_get("/api/list", self.list)
        app.router.add_get("/api/state", self.state)
        app.router.add_get("/api/metrics", self.metrics)
        app.router.add_get("/api/document", self.document)
        app.router.add_get("/api/member", self.member)
        app.router.add_get("/api/film", self.film)
        app.router.add_get("/api/thumb", self.thumb)
        app.router.add_get("/api/comic", self.comic)
        app.router.add_get("/api/audit", self.audit)
        app.router.add_get("/api/traffic", self.traffic)
        app.router.add_get("/api/library", self.library)
        app.router.add_get("/api/related", self.related)
        app.router.add_get("/api/playlist", self.playlist)
        app.router.add_get("/api/file", self.file)
        app.router.add_get("/api/versions", self.versions)
        app.router.add_get("/api/health", self.health)
        app.router.add_get("/api/safety", self.safety)
        app.router.add_get("/api/watch", self.watch)
        app.router.add_get("/api/subtitle", self.subtitle)
        app.router.add_get("/api/report", self.report)
        app.router.add_put("/api/file", self.upload)
        app.router.add_get("/api/chats", self.chats)
        app.router.add_get("/api/qr.svg", self.qr)
        app.router.add_post("/api/do/{action}", self.do)
        app.router.add_static("/web", WEB)
        self.app = app
        self.phone = Phone(engine, self)
        self._runner: web.AppRunner | None = None

    @staticmethod
    def _bare_dav(dav):
        async def handle(request):
            request.match_info["path"] = ""
            return await dav.handle(request)
        return handle

    async def start(self, port: int = 0) -> int:
        self._runner = web.AppRunner(self.app, access_log=None, shutdown_timeout=2)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.e.drive.port = self.port
        await self.phone.tend()
        return self.port

    async def stop(self) -> None:
        await self.phone.stop()
        if self._runner:
            await self._runner.cleanup()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?ticket={self.ticket}"

    # ------------------------------------------------------------ who may talk to us

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        """Only our own window: right Host (DNS rebinding), right Origin (other sites), right cookie."""
        if request.host != f"127.0.0.1:{self.port}":
            return web.Response(status=421)
        if request.path == "/dav" or request.path.startswith("/dav/"):
            return await handler(request)
        if request.headers.get("Origin", f"http://{request.host}") != f"http://{request.host}":
            return web.Response(status=403)
        if "Authorization" in request.headers:
            key = access.find(self.e.config["api_keys"], request.headers["Authorization"])
            if key is None:
                self.e.notices.write("key", "refused")
                return web.json_response({"error": "That key is not valid."}, status=401)
            if not access.allowed(key, request.method, request.path):
                return web.json_response({"error": "That key does not allow this."}, status=403)
            return await self._answer(request, handler)
        cookie = f"vaultmesh_{self.port}"
        ok = hmac.compare_digest(request.cookies.get(cookie, "").encode(), self.ticket.encode())
        if not ok:
            if request.path == "/" and hmac.compare_digest(request.query.get("ticket", "").encode(), self.ticket.encode()):
                res = web.Response(status=302, headers={"Location": "/"})
                res.set_cookie(cookie, self.ticket, httponly=True, samesite="Strict")
                return res
            return web.Response(status=401, text="Open VaultMesh from its window or tray icon.")
        if request.path not in ("/api/live", "/api/do/show", "/api/do/watched"):
            self.e.touched = time.monotonic()
        return await self._answer(request, handler)

    async def _answer(self, request, handler):
        try:
            res = await handler(request)
        except (ManifestError, Locked, Cancelled, Gone, ValueError, OSError) as e:
            res = web.json_response({"error": clean(e)}, status=status_of(e))
        except web.HTTPException:
            raise
        except Exception as e:  # noqa: BLE001 - Telegram errors arrive here too, with readable messages
            self.e.fail(f"{request.path}", e)
            res = web.json_response({"error": clean(e)}, status=500)
        if not res.prepared:
            res.headers.setdefault("X-Content-Type-Options", "nosniff")
            res.headers.setdefault("Content-Security-Policy", CSP)
            res.headers.setdefault("Cache-Control", "no-store")
        return res

    # ------------------------------------------------------------ reading

    async def index(self, request):
        return web.FileResponse(WEB / "index.html")

    async def state(self, request):
        """The part of the state that other programs need; nothing about the account."""
        s = self.e.state()
        return web.json_response({k: s[k] for k in ("status", "offline", "stats", "transfers", "sync", "paused", "frozen", "drive")}
                                 | {"locked": s["vault"]["locked"], "read_only": s["settings"]["read_only"]})

    async def metrics(self, request):
        values = self.m.stats() | {"cache_bytes": self.e.cache.bytes, "transfers": len(self.e.transfers)}
        return web.Response(text=metrics.prometheus(values), headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"})

    def _document(self, request) -> Node:
        n = self.m.need(request.query.get("path", ""))
        if n.is_dir or n.size > documents.LIMIT:
            raise ValueError("This file is too large to show here.")
        return n

    async def document(self, request):
        """Text, tables or members of a document, as plain data."""
        n, name = self._document(request), request.query.get("path", "").lower()
        kind = "tar.gz" if name.endswith((".tar.gz", ".tgz")) else split_ext(name)[1].lstrip(".")
        file = StoredFile(self.e, n, asyncio.get_running_loop(), 4 << 20)
        try:
            return web.json_response(await asyncio.to_thread(documents.preview, file, "zip" if kind == "cbz" else kind))
        except OSError:
            raise
        except Exception:  # noqa: BLE001 - anything may be wrong with a file from outside
            raise ValueError("This document cannot be shown here.") from None

    async def member(self, request):
        """One file out of an archive, always as a download."""
        n, name = self._document(request), request.query["name"]
        got = await asyncio.to_thread(documents.read_member, StoredFile(self.e, n, asyncio.get_running_loop(), 4 << 20), name)
        return web.Response(body=base64.b64decode(got["base64"]), content_type="application/octet-stream",
                            headers={"Content-Disposition": _disposition("attachment", name.rsplit("/", 1)[-1])})

    def _full(self, n: Node) -> dict:
        return self._row(n, self.m.path_of(n))

    async def comic(self, request):
        """The pages of a comic, or with `name` one of them."""
        n = self.m.need(request.query.get("path", ""))
        file = StoredFile(self.e, n, asyncio.get_running_loop(), 1 << 20)
        try:
            if "name" not in request.query:
                return web.json_response({"pages": await asyncio.to_thread(comics.pages, file)})
            data = await asyncio.to_thread(comics.page, file, request.query["name"])
        except OSError:
            raise
        except Exception:  # noqa: BLE001 - anything may be wrong with a file from outside
            raise ValueError("This comic cannot be read.") from None
        return web.Response(body=data, content_type=_type(request.query["name"]).split(";")[0])

    async def audit(self, request):
        rows = await asyncio.to_thread(self.e.notices.rows)
        for r in rows:
            if r["action"] == "open" and (n := self.m.by_id(r["outcome"])):
                r["name"] = n.name
        return web.json_response({"rows": rows, "broken": self.e.notices.broken})

    async def traffic(self, request):
        await self.e.notices.keep_day()
        return web.json_response(self.m.local("traffic", {}))

    async def thumb(self, request):
        n = self.m.by_id(request.query.get("id", ""))
        if n is None or n.dead:
            raise ValueError("That file is gone.")
        return web.Response(body=await self.e.library.thumb(n), content_type="image/jpeg", headers={"Cache-Control": "no-store"})

    async def library(self, request):
        lib, facts = self.e.library, self.e.library.facts()
        exts = set(query.KINDS["photos"].split())
        pictures = [n for n in self.m.files() if split_ext(n.name)[1].lstrip(".").lower() in exts]

        def taken(n):
            got = facts.get(n.id, {}).get("date", "")
            return got[:10].replace(":", "-") + got[10:] if got else datetime.fromtimestamp(n.mtime).isoformat(" ", "seconds")
        shown = sorted(((taken(n), n) for n in pictures), key=lambda x: x[0], reverse=True)[:3000]
        tags = Counter(t for tags in self.m.shared_prefix("tag:").values() for t in tags)
        return web.json_response({"photos": [self._full(n) | {"taken": t} for t, n in shown], "tags": tags.most_common(200),
                                  "alike": [[self._full(n) for n in g] for g in lib.alike()[:60]]})

    async def related(self, request):
        n = self.m.by_id(request.query.get("id", ""))
        return web.json_response([self._full(o) | {"why": why} for o, why in self.e.library.related(n)] if n and not n.dead else [])

    async def playlist(self, request):
        ids = (self.m.shared(f"play:{request.query.get('id', '')}") or {}).get("ids", [])
        return web.json_response({"rows": [self._full(n) for i in ids if (n := self.m.by_id(i)) and not n.dead]})

    async def frames(self, request):
        """Pictures of a film. Without `make`, only when they were made before."""
        n = self.m.need(request.query.get("path", ""))
        if "make" not in request.query:
            return web.json_response({"rows": self.e.keys.shelf(n).get(f"strip:{self.e._seen(n)}") or []})
        return web.json_response({"rows": await self.e.film_pictures(n)})

    async def sound(self, request):
        n = self.m.need(request.query.get("path", ""))
        source = self.e.film_with_sound(n, int(request.query["track"]), float(request.query.get("from", 0)))
        first = await anext(source)  # an error here is still a proper answer
        out = web.StreamResponse(headers={"Content-Type": "video/mp4", "Cache-Control": "no-store"})
        try:
            await out.prepare(request)
            await out.write(first)
            async for data in source:
                await out.write(data)
        except ConnectionError:
            pass
        finally:
            await source.aclose()
        return out

    async def film(self, request):
        return web.json_response(await self.e.film(self.m.need(request.query.get("path", ""))))

    async def live(self, request):
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        changed = asyncio.Event()
        changed.set()
        self.e.listeners.add(changed.set)
        wake = changed.set

        async def push():
            while True:
                await changed.wait()
                changed.clear()
                await ws.send_json(self.e.state())
                await asyncio.sleep(0.25)
        task = asyncio.create_task(push())
        try:
            async for msg in ws:
                if msg.type is WSMsgType.ERROR:
                    break
        finally:
            task.cancel()
            self.e.listeners.discard(wake)
        return ws

    def _row(self, n: Node, path: str, tags=None, chosen=None) -> dict:
        if tags is None:
            tags = self.m.shared(f"tag:{n.id}")
        return {"id": n.id, "name": n.name, "path": path, "dir": n.is_dir, "size": n.size, "mtime": n.mtime,
                "tags": tags or [], "sealed": any("s" in p for p in n.parts), "parts": len(n.parts),
                "borrowed": bool(n.parts) and not all(p.get("o") for p in n.parts),
                "offline": self.e.offline_files.state(n, self.m, chosen)}

    async def list(self, request):
        if q := request.query.get("q"):
            return web.json_response({"rows": [self._row(n, self.m.path_of(n)) for n in self.m.search(q)]})
        if "trash" in request.query:
            return web.json_response({"rows": [self._row(n, "") | {"dead": n.dead} for n in self.m.trash()]})
        node = self.m.need(request.query.get("path", "/"))
        path = self.m.path_of(node)
        links = self.e.harbor.links()
        pins = set(self.e.offline_files.pins())
        inherited = self.e.offline_files.chosen(node, self.m, pins)
        rows = [self._row(n, f"{path.rstrip('/')}/{n.name}", tags, inherited or n.id in pins)
                | ({"channel": True} if n.id in links else {}) for n, tags in self.m.tagged_children(node.id)]
        return web.json_response({"path": path, "rows": rows})

    async def file(self, request):
        n = self.m.need(request.query.get("path", ""))
        if n.is_dir:
            raise ValueError("That is a folder.")
        res_type = _type(n.name)
        inline = "download" not in request.query and INLINE.match(res_type)
        headers = {"Content-Type": res_type, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
                   "Content-Security-Policy": "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'"
                   if res_type != "application/pdf" else "default-src 'self'; object-src 'self'",
                   "Content-Disposition": _disposition("inline" if inline else "attachment", n.name)}
        first = request.headers.get("Range", "bytes=0-").startswith("bytes=0-")
        if first and request.method == "GET":
            self.m.opened(n.id)
            self.e.note_opened(n)
            self.e.notices.write("open", n.id)
        return await send_file(request, self.e, n, headers)

    async def safety(self, request):
        return web.json_response({"lists": self.e.history.rows(), "usual": await asyncio.to_thread(suggested)})

    async def watch(self, request):
        """What the player needs besides the film: where it was left, and subtitles lying next to it."""
        n = self.m.need(request.query.get("path", ""))
        stem = fold(split_ext(n.name)[0])
        subs = [c for c in self.m.children(n.parent) if not c.is_dir and c.name.lower().endswith((".srt", ".vtt"))
                and fold(c.name).startswith(stem)]
        return web.json_response({"at": (self.m.shared(f"watch:{n.id}") or {}).get("t", 0), "subtitles": [
            {"path": self.m.path_of(c), "label": c.name[len(stem):].strip(". ").rsplit(".", 1)[0].strip(".") if "." in c.name[len(stem):].strip(". ")
             else "Subtitles"} for c in subs]})

    async def subtitle(self, request):
        n = self.m.need(request.query.get("path", ""))
        if "index" in request.query:
            if (text := self.e.keys.shelf(n).get(f"subs:{self.e._seen(n)}:{int(request.query['index'])}")) is None:
                raise ValueError("Those subtitles are not ready.")
            return web.Response(text=text, content_type="text/vtt", charset="utf-8")
        if n.is_dir or not n.name.lower().endswith((".srt", ".vtt")) or n.size > 5 << 20:
            raise ValueError("That is not a subtitle file.")
        raw = b"".join([c async for c in self.e.cargo.fetch(n.parts, 0, n.size)])
        return web.Response(text=to_vtt(raw), content_type="text/vtt", charset="utf-8")

    async def report(self, request):
        return web.Response(text=await report.write(self.e), content_type="text/plain", charset="utf-8",
                            headers={"Content-Disposition": _disposition("attachment", "vaultmesh-report.txt")})

    async def versions(self, request):
        return web.json_response([{"id": v.id, "size": v.size, "mtime": v.mtime, "replaced": v.dead}
                                  for v in self.m.versions(request.query["id"])])

    async def health(self, request):
        def row(n):
            return self._row(n, self.m.path_of(n))
        return web.json_response({"biggest": [row(n) for n in self.m.biggest(30)],
                                  "duplicates": [[row(n) for n in g] for g in self.m.duplicates()[:100]],
                                  "space": self.e.library.efficiency()})

    async def upload(self, request):
        """A whole file, or with `id`, `at` and `size` one piece of it. The last piece answers with the stored file."""
        q = request.query
        if "id" not in q:
            n = await self._receive(q, request.content.iter_any(), request.content_length)
            return web.json_response(self._row(n, self.m.path_of(n)))
        key, at, size = q["id"], int(q["at"]), int(q["size"])
        if at == 0 and key not in self._inboxes:
            box = self._inboxes[key] = Inbox(size)
            box.task = asyncio.create_task(self._receive(q, box.source(), size))
            box.task.add_done_callback(lambda t: t.cancelled() or t.exception())  # the page may be gone by then
        box = self._inboxes.get(key)
        if box is None or box.got != at:
            raise ValueError("This upload was interrupted. Upload the file again.")
        try:
            async for chunk in request.content.iter_any():
                await box.put(chunk)
            if box.got < size:
                return web.json_response({"got": box.got})
            n = await box.task
        except BaseException:
            box.task.cancel()
            await asyncio.gather(box.task, return_exceptions=True)
            self._inboxes.pop(key, None)
            raise
        del self._inboxes[key]
        return web.json_response(self._row(n, self.m.path_of(n)))

    async def _receive(self, query, source, size):
        path, stamp = query["path"], query.get("mtime")
        if "keep" not in query:
            return await self.e.receive(path, source, size, float(stamp) if stamp else None)
        head, _, name = path.rpartition("/")
        folder = self.m.find(head or "/")  # a new folder is made by the first file that arrives
        path = f"{head}/{self.m.free_name(folder.id if folder else '', name, lambda n: fold(f'{head}/{n}') in self._arriving)}"
        self._arriving.add(fold(path))
        try:
            return await self.e.receive(path, source, size, float(stamp) if stamp else None)
        finally:
            self._arriving.discard(fold(path))

    async def chats(self, request):
        self.e._need_ready()
        on, links = self.e.harbor.sources(), {v["chat"] for v in self.e.harbor.links().values()}
        return web.json_response([{"chat": c.chat, "title": c.title, "kind": c.kind, "mine": c.mine, "private": c.private,
                                   "importing": c.chat in on, "folder": c.chat in links} for c in await self.e.carrier.chats()])

    async def qr(self, request):
        import segno

        if not self.e.qr:
            raise web.HTTPNotFound
        svg = io.BytesIO()
        segno.make(self.e.qr["url"], error="m").save(svg, kind="svg", scale=8, border=2, dark="#000", light="#fff")
        return web.Response(body=svg.getvalue(), content_type="image/svg+xml")

    # ------------------------------------------------------------ doing

    async def do(self, request):
        fn = getattr(self, "act_" + request.match_info["action"].replace("-", "_"), None)
        if fn is None or request.content_type != "application/json":
            raise web.HTTPNotFound
        name = request.match_info["action"].replace("-", "_")
        try:
            out = await fn(**(await request.json()))
        except Exception:
            if name in AUDITED:
                self.e.notices.write(name, "refused")
            raise
        if name in AUDITED:
            self.e.notices.write(name)
        return web.json_response(out if out is not None else {"ok": True})

    # account
    async def act_app_key(self, api_id, api_hash):
        await self.e.set_app_key(api_id, api_hash)

    async def act_qr(self):
        await self.e.begin_qr()

    async def act_phone(self, phone):
        await self.e.begin_phone(phone)

    async def act_code(self, code):
        await self.e.enter_code(code)

    async def act_password(self, password):
        await self.e.enter_password(password)

    async def act_cancel_login(self):
        await self.e.cancel_login()

    async def act_sign_out(self):
        await self.e.sign_out()

    # files
    async def act_mkdir(self, path):
        self.e._check_writable()
        self.m.mkdir(path)

    async def act_move(self, src, dst):
        self.e._check_writable()
        self.m.move(src, dst, overwrite=False)

    async def act_copy(self, src, dst):
        self.e._check_writable()
        self.m.copy(src, dst, overwrite=False)

    async def act_delete(self, paths):
        self.e._check_writable()
        for p in paths:
            self.m.remove(p)

    async def act_restore(self, id):
        self.e._check_writable()
        return {"path": self.m.path_of(self.m.restore(id))}

    async def act_revert(self, id, version):
        self.e._check_writable()
        self.m.revert(id, version)

    async def act_verify(self, paths):
        return await self.e.verify(paths)

    async def act_merge_duplicates(self):
        return await self.e.merge_duplicates()

    async def act_thaw(self, undo):
        return {"restored": self.e.thaw(bool(undo))}

    async def act_dismiss(self, id=None):
        self.e.dismiss(id)

    async def act_empty_trash(self, id=None):
        self.e._check_writable()
        self.e.history.save()  # shows later what was there, even though the contents are gone
        await self.e.empty_trash(id)

    async def act_pause(self, on, id=None):
        self.e.pause(bool(on), id)

    async def act_prefer(self, id, on=True):
        self.e.prefer(id, bool(on))

    async def act_offline(self, paths, on):
        for p in paths:
            self.e.offline_files.pin(self.m.need(p), bool(on))
        self.e.emit()
        self.e.spawn(self.e.offline_files.tend(), "Could not keep files on this computer")

    async def act_watched(self, path, at, share=False):
        """The page reports often; other computers hear about it only when playing stops."""
        n = self.m.need(path)
        if share and self.m.shared(f"watch:{n.id}", {"t": 0})["t"] != int(at):
            self.m.share(f"watch:{n.id}", {"t": int(at)})

    # safety
    async def act_vault_lock(self):
        await self.e.vault_lock()

    async def act_recovery_key(self, passphrase):
        return {"key": await self.e.vault_recovery_key(passphrase)}

    async def act_vault_recover(self, key, passphrase):
        await self.e.vault_recover(key, passphrase)

    async def act_vault_rotate(self, passphrase):
        await self.e.vault_rotate(passphrase)

    async def act_rebuild(self):
        return await self.e.rebuild()

    async def act_devices(self):
        self.e._need_ready()
        return {"rows": await self.e.carrier.devices()}

    async def act_end_device(self, id):
        self.e._need_ready()
        await self.e.carrier.end_device(id)
        self.e.log("A device was signed out of your Telegram account.")

    async def act_save_list(self):
        self.e._need_ready()
        return {"name": self.e.history.save(always=True)}

    async def act_restore_list(self, name):
        return await self.e.history.restore(name)

    async def act_film_subtitles(self, path):
        await self.e.film_subtitles(self.m.need(path))

    async def act_open_file(self, path):
        await asyncio.to_thread(self.e.drive.open_file, self.m.path_of(self.m.need(path)))

    async def act_use_provider(self, name, options):
        await self.e.use_provider(name, dict(options))

    async def stores(self, request):
        self.e._need_ready()
        fleet = self.e.fleet
        return web.json_response({"kinds": providers.names(self.e.config.root)} | (fleet.view() if fleet else {"rows": []}))

    def _fleet(self):
        if not self.e.fleet:
            raise ValueError("Connect another storage first.")
        return self.e.fleet

    async def act_phone_pair(self, name="Phone"):
        """A new key and the QR code that carries it. Shown once."""
        import segno

        await self.phone.tend()
        if self.phone.error:
            raise ValueError(self.phone.error)
        self.phone.link("")  # says what is missing before a key is made
        key, row = access.make(name, True)
        self.e.config.update(api_keys=[*self.e.config["api_keys"], row | {"phone": True}])
        link, svg = self.phone.link(key), io.BytesIO()
        segno.make(link, error="m").save(svg, kind="svg", scale=6, border=2, dark="#000", light="#fff")
        self.e.emit()
        return {"link": link, "svg": base64.b64encode(svg.getvalue()).decode()}

    async def act_lan_look(self):
        self.e._need_ready()
        await self.e.lan.tend()
        if self.e.lan.error:
            raise ValueError(self.e.lan.error)

    async def act_lan_text(self, device, text):
        await self.e.lan.send_text(device, text)

    async def act_lan_file(self, device, path):
        await self.e.lan.send_file(device, path)

    async def act_lan_forget(self):
        self.e.lan.received = []
        self.e.emit()

    async def act_party_host(self, path):
        self.e.lan.host(path)

    async def act_party_list(self):
        return {"rows": await self.e.lan.parties()}

    async def act_party_join(self, device):
        return {"path": await self.e.lan.join(device)}

    async def act_party_leave(self):
        self.e.lan.leave()

    async def act_party_follow(self, at, playing, action=""):
        return await self.e.lan.follow(float(at), bool(playing), str(action))

    async def act_drive_add(self, path, label="", letter=""):
        await self.e.drive.show(self.e.drive.add(path, label, letter))

    async def act_drive_show(self, id, on=True):
        await (self.e.drive.show(id) if on else self.e.drive.hide(id))

    async def act_drive_drop(self, id):
        await self.e.drive.drop(id)

    async def act_sync_add(self, folder, to, folders=None):
        self.e._check_writable()
        return self.e.syncs.add(folder, to, folders)

    async def act_sync_drop(self, id):
        self.e.syncs.drop(id)

    async def act_sync_choose(self, id, folders=None):
        self.e.syncs.choose(id, folders)

    async def act_sync_now(self, id, sure=False):
        return await self.e.syncs.run(id, bool(sure))

    async def act_conflict(self, id, keep):
        await self.e.syncs.settle(id, keep)

    async def act_store_add(self, name, options, label=""):
        self.e._check_writable()
        self.e._gather(force=True)
        await self.e.fleet.add(name, dict(options), str(label))
        self.e.emit()

    async def act_store_drop(self, id):
        self.e._check_writable()
        await self._fleet().drop(id)

    async def act_store_copies(self, mode, to=(), parity=1):
        self.e._check_writable()
        self._fleet().set_policy(mode, list(to), int(parity))
        self.e._due["fleet"] = 0

    async def act_store_place(self, folder="", to=""):
        self.e._check_writable()
        self._fleet().set_place(folder, to)

    async def act_store_move(self, src="", dst="", stop=False):
        self.e._check_writable()
        if stop:
            self.m.set_local("migrate", None)
        else:
            self._fleet().migrate(src, dst)
            self.e._due["fleet"] = 0

    async def act_store_repair(self):
        self.e._check_writable()
        return await self._fleet().heal_all()

    async def act_store_recover(self, id, passphrase=""):
        return await self._fleet().recover(id, passphrase)

    async def act_folder_as_of(self, path, when):
        return self.e.history.folder_as_of(path, float(when))

    async def act_keep_rule(self, id=None, folder=None, days=30, version_days=30, versions=0, thin=False):
        """Without a folder the rule is removed."""
        self.e._check_writable()
        self.m.share(f"keep:{id or secrets.token_hex(4)}", retention.clean(folder, days, version_days, versions, thin) if folder else None)

    async def act_sort_rule(self, id=None, folder=None, to="", kind="", pattern=""):
        self.e._check_writable()
        self.m.share(f"sort:{id or secrets.token_hex(4)}", sorter.clean(folder, to, kind, pattern) if folder else None)
        self.e._due["sort"] = 0

    async def act_tag(self, paths, add=(), remove=()):
        self.e._check_writable()
        self.e.library.tag([self.m.need(p) for p in paths], add, remove)

    async def act_keep_search(self, id=None, name="", query=""):
        self.e.library.keep_search(id, name, query)

    async def act_playlist(self, id=None, name=None, paths=None, add=None):
        """`paths` replaces the list, `add` puts files at its end, an empty `name` removes it."""
        ids = None if paths is None else [self.m.need(p).id for p in paths]
        if add is not None:
            now = (self.m.shared(f"play:{id}") or {}).get("ids", [])
            ids = now + [i for p in add if (i := self.m.need(p).id) not in now]
        return {"id": self.e.library.playlist(id, name, ids)}

    async def act_rename_many(self, paths, rule, really=False):
        if really:
            self.e._check_writable()
        return {"names": self.e.library.rename(paths, dict(rule), bool(really))}

    async def act_priority(self, id, level):
        self.e.prioritise(id, level)

    async def act_make_key(self, name, write=False):
        key, row = access.make(name, write)
        self.e.config.update(api_keys=[*self.e.config["api_keys"], row])
        self.e.emit()
        return {"key": key}

    async def act_drop_key(self, id):
        self.e.config.update(api_keys=[k for k in self.e.config["api_keys"] if k["id"] != id])
        self.e.emit()

    async def act_save_copy(self, path, folder):
        self.e.save_copy(path, folder)

    async def act_backup_add(self, folder, git=False):
        return await self.e.backups.add_found(folder, bool(git))

    async def act_name_list(self, label):
        return {"name": self.e.history.save(label=label or "Named copy")}

    async def act_forget_list(self, name):
        self.e.history.forget(name)

    async def act_look_for_lost(self):
        return await self.e.rebuild(only_look=True)

    async def act_hook(self, id=None, url="", names=False):
        return self.e.notices.set_hook(id, url, names)

    async def act_clear_clipboard(self, value):
        """A secret was copied: empty the clipboard in a minute, unless something else is in it by then."""
        async def later():
            await asyncio.sleep(CLIPBOARD_SECONDS)
            await asyncio.to_thread(clipboard.clear, value)
        self.e.spawn(later(), "Could not empty the clipboard")

    async def act_cast_look(self):
        return {"players": await self.e.caster.look()}

    async def act_cast(self, index, path):
        n = self.m.need(path)
        await self.e.caster.play(int(index), n, _type(n.name).split(";")[0])

    async def act_cast_stop(self):
        await self.e.caster.stop()

    async def act_backup_drop(self, id):
        self.e.backups.drop(id)

    async def act_backup_now(self):
        self.e._check_writable()
        self.e.spawn(self.e.backups.run(), "Backup failed")

    async def act_cancel(self, id):
        self.e.cancel(id)

    # drive
    async def act_mount(self):
        await self.e.drive.mount()

    async def act_unmount(self):
        await self.e.drive.unmount()

    async def act_open_drive(self):
        self.e.drive.open_in_files()

    async def act_get_rclone(self):
        d = self.e.drive

        def report(text):
            d.busy = text
            self.e.emit()
        report("Looking up rclone")
        try:
            await tools.fetch_rclone(self.e.config.root, report)
            self.e.log("rclone is installed.")
        finally:
            report("")

    async def act_get_winfsp(self):
        self.e.drive.busy = "Installing WinFsp"
        self.e.emit()
        try:
            await tools.install_winfsp()
            self.e.log("WinFsp is installed.")
        finally:
            self.e.drive.busy = ""
            self.e.emit()

    # sync, channels, imports
    async def act_sync(self):
        await self.e.exchange()
        await self.e.harbor.tend_folders()

    async def act_check(self):
        return {"dropped": await self.e.harbor.notice_deletions()}

    async def act_import_from(self, chats):
        self.e._check_writable()
        known = {c.chat: c for c in await self.e.carrier.chats()}
        for chat in self.e.harbor.sources():
            if chat not in chats:
                self.m.share(f"import:{chat}", None)
        for chat in chats:
            if chat in known and chat not in self.e.harbor.sources():
                self.m.share(f"import:{chat}", {"title": known[chat].title, "at": time.time()})

    async def act_import_now(self):
        self.e._check_writable()
        self.e.start_import()

    async def act_link(self, chat, title):
        self.e._check_writable()
        return {"path": self.m.path_of(self.e.harbor.link(chat, title))}

    async def act_unlink(self, id):
        self.e._check_writable()
        self.e.harbor.unlink(id)

    # vault and settings
    async def act_vault_create(self, passphrase):
        await self.e.vault_create(passphrase)

    async def act_vault_unlock(self, passphrase):
        await self.e.vault_unlock(passphrase)

    async def act_vault_change(self, old, new):
        await self.e.vault_change(old, new)

    async def act_folder_protect(self, path, passphrase):
        return {"key": await self.e.keys.protect(path, passphrase)}

    async def act_folder_unlock(self, id, passphrase):
        await self.e.keys.unlock(id, passphrase)

    async def act_folder_lock(self, id):
        self.e.keys.lock(id)

    async def act_folder_change(self, id, old, new):
        await self.e.keys.change(id, old, new)

    async def act_folder_unprotect(self, id, passphrase):
        await self.e.keys.unprotect(id, passphrase)

    async def act_hello(self, on):
        await self.e.keys.hello_on() if on else self.e.keys.hello_off()

    async def act_hello_open(self):
        await self.e.keys.hello_open()

    async def act_fido_add(self, name="Security key"):
        await self.e.keys.fido_add(name)

    async def act_fido_open(self):
        await self.e.keys.fido_open()

    async def act_fido_drop(self, id):
        self.e.keys.fido_drop(id)

    async def act_vault_seal(self, on):
        self.e.vault_seal(bool(on))

    async def act_settings(self, **values):
        await self.e.configure(values)
        if "phone" in values:
            await self.phone.tend()
            if values["phone"] and self.phone.error:
                raise ValueError(self.phone.error)
        if "lan" in values and self.e.status == "ready":
            self.e.spawn(self.e.lan.tend(), "Could not use the local network")

    async def act_autostart(self, on=None):
        from . import autostart
        if on is not None:
            autostart.turn(bool(on))
        return {"on": autostart.is_on()}

    async def act_pick_folder(self):
        if not self.on_pick_folder:
            raise ValueError("Type the folder path instead.")
        return {"path": await asyncio.to_thread(self.on_pick_folder)}

    async def act_clear_cache(self):
        self.e.cache.clear()
        self.e.emit()

    async def act_show(self):
        self.on_show()

    async def act_icons(self, on):
        await self.e.icons.switch(bool(on))

    async def act_update_look(self, get=False):
        return {"newer": await self.e.updates.look(bool(get))}

    async def act_update_use(self, version):
        self.e.updates.choose(version)
        await self.act_quit()

    async def act_quit(self):
        if self.on_quit:
            asyncio.get_running_loop().call_later(0.2, self.on_quit)


def _type(name: str) -> str:
    import mimetypes
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    code = name.rsplit(".", 1)[-1].lower() in ("md", "log", "ini", "py", "js", "ts", "css", "json", "csv", "yml", "yaml",
                                               "toml", "sh", "c", "h", "cpp", "java", "go", "rs", "sql", "srt")
    return "text/plain; charset=utf-8" if kind == "text/plain" or code else kind


def to_vtt(raw: bytes) -> str:
    """Browsers only take WebVTT. SRT differs in its header and in the commas of its times."""
    for code in ("utf-8-sig", "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252", "latin-1"):
        try:
            text = raw.decode(code)
            break
        except UnicodeDecodeError:
            continue
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("WEBVTT"):
        return text
    return "WEBVTT\n\n" + re.sub(r"(\d\d:\d\d:\d\d),(\d{3})", r"\1.\2", text)


def _disposition(kind: str, name: str) -> str:
    from urllib.parse import quote
    return f"{kind}; filename*=UTF-8''{quote(name, safe='')}"


def clean(e: BaseException) -> str:
    """Telethon appends which request failed; people do not need that."""
    if isinstance(e, KeyError | TypeError):
        return "The request was incomplete."
    return re.sub(r"\s*\(caused by .*\)$", "", str(e)) or type(e).__name__
