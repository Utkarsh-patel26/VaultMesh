"""What files contain: words, names inside archives, when and where photos were taken, and which look alike. Also tags, saved
searches and playlists.

Reading downloads files, so it only runs when the owner asked for it ("read_files"). What was read stays on this computer, in the
encrypted database and the encrypted shelf. Tags, saved searches and playlists travel with the file list."""

import asyncio
import base64
import io
import json
import secrets
import time
from collections import defaultdict

from . import documents, photos, query, renaming
from .manifest import Node, content, fold, ref, split_ext
from .textindex import TextIndex

PICTURES = set("jpg jpeg png webp bmp gif tif tiff".split())
WORDS = set("txt md log json ini xml yml yaml toml srt vtt html py js ts css c h cpp java go rs sql sh bat ps1".split())
PAPERS = set("docx xlsx pptx epub csv zip cbz tar tgz".split())
PICTURE_LIMIT, PAPER_LIMIT, WORDS_LIMIT = 40 << 20, 32 << 20, 1 << 20
TEXT_KEPT = 400_000      # characters of one file
RUN_SECONDS, ALIKE = 45, 6


def kind_of(n: Node) -> str:
    ext = split_ext(n.name)[1].lstrip(".").lower()
    if ext in PICTURES and n.size <= PICTURE_LIMIT:
        return "picture"
    if (ext in PAPERS or ext == "pdf") and n.size <= PAPER_LIMIT:
        return "paper"
    return "words" if ext in WORDS else ""


def words_of(data: bytes, ext: str) -> str:
    if ext == "pdf":
        import pypdf
        out, size = [], 0
        for page in pypdf.PdfReader(io.BytesIO(data)).pages:
            out.append(page.extract_text() or "")
            size += len(out[-1])
            if size > TEXT_KEPT:
                break
        return "\n".join(out)
    if ext in PAPERS:
        got = documents.preview(io.BytesIO(data), {"cbz": "zip", "tgz": "tar.gz"}.get(ext, ext))
        if "members" in got:
            return "\n".join(m["name"] for m in got["members"])
        return got.get("text") or "\n".join(" ".join(map(str, row)) for t in got.get("tables", {}).values() for row in t)
    return data.decode("utf-8", "replace")


def thumbnail(data: bytes, side: int = 320) -> bytes:
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as im:
        if im.width * im.height > 100_000_000:
            raise ValueError("This picture is too large to show small.")
        im.draft("RGB", (side * 2, side * 2))
        small = ImageOps.exif_transpose(im).convert("RGB")
        small.thumbnail((side, side))
        out = io.BytesIO()
        small.save(out, "JPEG", quality=80)
        return out.getvalue()


class Library:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest
        self.m.db.execute("CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY, stamp TEXT NOT NULL, seen TEXT NOT NULL, data TEXT NOT NULL)")
        self.index = TextIndex(self.m.db)
        self.m.lookup = self
        self.left = 0
        self._few = asyncio.Semaphore(3)

    # ------------------------------------------------------------ reading

    async def _bytes(self, n: Node, limit: int) -> bytes:
        return b"".join([c async for c in self.e.cargo.fetch(n.parts, 0, min(n.size, limit))])

    def _waiting(self) -> list[str]:
        """Files never read, or changed since."""
        rows = self.m.db.execute("SELECT n.id, n.name, n.size FROM nodes n LEFT JOIN facts f ON f.id=n.id WHERE n.dead=0 AND n.kind='f' "
                                 "AND n.size>0 AND (f.id IS NULL OR f.stamp<>n.stamp) ORDER BY n.size")
        found = [i for i, name, size in rows if kind_of(Node(i, "", name, "f", size))]
        records, seen = self.e.keys._records(), {}
        return [i for i in found if not self.e.keys.owner(self.m.by_id(i), records, seen)] if records else found

    async def tend(self) -> None:
        for (gone,) in self.m.db.execute("SELECT id FROM facts WHERE id NOT IN (SELECT id FROM nodes WHERE dead=0)").fetchall():
            self._forget(gone)
        if not self.e.config["read_files"]:
            self.left = 0
            return
        waiting, until = self._waiting(), time.monotonic() + RUN_SECONDS
        self.left = len(waiting)
        for node_id in waiting:
            if time.monotonic() > until or self.e.locked or self.e.offline or not self.e.in_hours() or not self.e.config["read_files"]:
                break
            if (n := self.m.by_id(node_id)) and not n.dead and not self.e.keys.owner(n):
                await self._read(n)
            self.left -= 1
        if waiting:
            self.e._due["read"] = time.monotonic() + (2 if self.left else 60)
            self.e.emit()

    async def _read(self, n: Node) -> None:
        seen = self.e._seen(n)
        row = self.m.db.execute("SELECT seen FROM facts WHERE id=?", (n.id,)).fetchone()
        if row and row[0] == seen:  # only renamed or moved
            self.m.db.execute("UPDATE facts SET stamp=? WHERE id=?", (n.stamp, n.id))
            return
        kind, ext, facts, text = kind_of(n), split_ext(n.name)[1].lstrip(".").lower(), {}, ""
        data = await self._bytes(n, WORDS_LIMIT if kind == "words" else n.size)
        try:
            if kind == "picture":
                about = await asyncio.to_thread(photos.metadata, io.BytesIO(data))
                facts = {k: v for k, v in about.items() if v} | {"hash": await asyncio.to_thread(photos.phash, io.BytesIO(data))}
                small = await asyncio.to_thread(thumbnail, data)
                await asyncio.to_thread(self.e.shelf.put, f"thumb:{seen}", base64.b64encode(small).decode())
            else:
                text = (await asyncio.to_thread(words_of, data, ext))[:TEXT_KEPT]
        except Exception:  # noqa: BLE001 - a broken or unusual file; it is looked at again when it changes
            facts = {"unreadable": True}
        if self.e.locked or not self.e.config["read_files"]:
            return
        self.m.db.execute("INSERT OR REPLACE INTO facts VALUES(?,?,?,?)", (n.id, n.stamp, seen, json.dumps(facts)))
        if text.strip():
            self.index.replace(n.id, text)
        elif row:
            self.index.remove(n.id)

    def _forget(self, node_id: str) -> None:
        self.m.db.execute("DELETE FROM facts WHERE id=?", (node_id,))
        self.index.remove(node_id)

    def clear(self) -> None:
        self.m.db.execute("DELETE FROM facts; DELETE FROM vm_text;").fetchall()
        self.left = 0

    async def thumb(self, n: Node) -> bytes:
        name, shelf = f"thumb:{self.e._seen(n)}", self.e.keys.shelf(n)
        if (kept := await asyncio.to_thread(shelf.get, name)) is None:
            if kind_of(n) != "picture":
                raise ValueError("There is no small picture of this file.")
            async with self._few:
                data = await self._bytes(n, n.size)
                try:
                    kept = base64.b64encode(await asyncio.to_thread(thumbnail, data)).decode()
                except ValueError:
                    raise
                except Exception:  # noqa: BLE001
                    raise ValueError("This picture cannot be read.") from None
                await asyncio.to_thread(shelf.put, name, kept)
        return base64.b64decode(kept)

    # ------------------------------------------------------------ what search asks (query.py)

    def facts(self) -> dict[str, dict]:
        return {i: json.loads(d) for i, d in self.m.db.execute("SELECT id, data FROM facts WHERE data<>'{}'")}

    def tagged(self, tag: str) -> set[str]:
        return {i for i, tags in self.m.shared_prefix("tag:").items() if any(fold(t) == fold(tag) for t in tags)}

    def with_text(self, words: str) -> set[str]:
        return {r["id"] for r in self.index.search(words, 100)}

    # ------------------------------------------------------------ tags, saved searches, playlists

    def tag(self, nodes: list[Node], add: list[str], remove: list[str]) -> None:
        def clean(tags):
            return [" ".join(str(t).split())[:40] for t in tags if str(t).strip()]
        drop = {fold(t) for t in clean(remove)}
        for n in nodes:
            now = [t for t in self.m.shared(f"tag:{n.id}") or [] if fold(t) not in drop]
            now += [t for t in clean(add) if fold(t) not in {fold(x) for x in now}]
            self.m.share(f"tag:{n.id}", now[:20] or None)

    def keep_search(self, id: str | None, name: str, text: str) -> None:
        if name:
            query.parse(query.view_of(text)[0], self)  # refuse what could never work
            if not text.strip():
                raise ValueError("Search for something first.")
        self.m.share(f"find:{id or secrets.token_hex(4)}", {"name": name.strip()[:60], "query": text.strip()} if name else None)

    def playlist(self, id: str | None, name: str | None, ids: list[str] | None) -> str:
        id = id or secrets.token_hex(4)
        was = self.m.shared(f"play:{id}") or {"name": "Playlist", "ids": []}
        gone = name == ""
        self.m.share(f"play:{id}", None if gone else {"name": (name or was["name"]).strip()[:60], "ids": was["ids"] if ids is None else ids[:5000]})
        return id

    def alike(self) -> list[list[Node]]:
        """Photos that look the same: another size, another format, a slight edit."""
        marks = {i: int(f["hash"], 16) for i, f in self.facts().items() if "hash" in f}
        lead = {i: i for i in marks}

        def top(i):
            while lead[i] != i:
                lead[i] = i = lead[lead[i]]
            return i
        shelves = defaultdict(list)  # differing in at most 6 bits leaves two of the eight bytes equal
        for i, h in marks.items():
            for b in range(8):
                shelves[b, h >> 8 * b & 255].append(i)
        for some in shelves.values():
            for k, a in enumerate(some[:2000]):
                for b in some[k + 1:2000]:
                    if (marks[a] ^ marks[b]).bit_count() <= ALIKE:
                        lead[top(a)] = top(b)
        groups = defaultdict(list)
        for i in marks:
            groups[top(i)].append(i)
        found = [[n for i in g if (n := self.m.by_id(i)) and not n.dead] for g in groups.values() if len(g) > 1]
        return sorted((sorted(g, key=lambda n: -n.size) for g in found if len(g) > 1), key=lambda g: -sum(n.size for n in g[1:]))

    def related(self, n: Node, limit: int = 12) -> list[tuple[Node, str]]:
        out: dict[str, tuple[Node, str]] = {}
        stem, mine = fold(split_ext(n.name)[0]), {ref(p) for p in n.parts}
        for c in self.m.children(n.parent):
            other = fold(split_ext(c.name)[0])
            if c.id != n.id and not c.is_dir and len(stem) > 2 and (other.startswith(stem) or len(other) > 2 and stem.startswith(other)):
                out[c.id] = c, "same name"
        for c in self.m._query("dead=0 AND kind='f' AND size=? AND id<>?", n.size, n.id) if n.size else ():
            if content(c) == content(n) or mine & {ref(p) for p in c.parts}:
                out.setdefault(c.id, (c, "same contents"))
        for t in self.m.shared(f"tag:{n.id}") or []:
            for i in self.tagged(t):
                if i != n.id and (c := self.m.by_id(i)) and not c.dead:
                    out.setdefault(i, (c, f"tagged {t}"))
        facts = self.facts()
        if when := facts.get(n.id, {}).get("date"):
            for i, f in facts.items():
                if i != n.id and f.get("date", "")[:13] == when[:13] and (c := self.m.by_id(i)) and not c.dead:
                    out.setdefault(i, (c, "taken in the same hour"))
        return list(out.values())[:limit]

    # ------------------------------------------------------------ renaming many

    def rename(self, paths: list[str], rule: dict, really: bool) -> list[dict]:
        nodes = [self.m.need(p) for p in paths]
        if len({n.parent for n in nodes}) != 1:
            raise ValueError("Choose files that lie in one folder.")
        if rule.get("kind") == "date":
            from datetime import date
            facts = self.facts()

            def day(n):
                taken = facts.get(n.id, {}).get("date", "")
                try:
                    return date(*map(int, taken[:10].split(":")))
                except (TypeError, ValueError):
                    return date.fromtimestamp(n.mtime)
            rule = rule | {"dates": [day(n) for n in nodes]}
        import re
        try:
            plan = renaming.preview([n.name for n in nodes], rule, [c.name for c in self.m.children(nodes[0].parent)])
        except (re.error, IndexError) as e:
            raise ValueError(f"That expression is not valid: {e}.") from None
        if really:
            if bad := next((r for r in plan if r["conflict"]), None):
                raise ValueError(f"{bad['new'] or 'An empty name'}: {bad['conflict'].lower()}.")
            folder = self.m.path_of(self.m.by_id(nodes[0].parent)).rstrip("/")
            todo = [(n, r["new"]) for n, r in zip(nodes, plan, strict=True) if r["old"] != r["new"]]
            for n, _ in todo:  # aside first, so names can be exchanged between files
                self.m.move(f"{folder}/{n.name}", f"{folder}/{n.id}.renaming", overwrite=False)
            for n, new in todo:
                self.m.move(f"{folder}/{n.id}.renaming", f"{folder}/{new}", overwrite=False)
        return plan

    # ------------------------------------------------------------ how well the space is used

    def efficiency(self) -> dict:
        live = older = stored = packed = 0
        messages, blocks = set(), set()
        for n in self.m.stored():
            live, older = (live, older + n.size) if n.dead else (live + n.size, older)
            for p in n.parts:
                if ref(p) not in messages:
                    messages.add(ref(p))
                    stored += p.get("w", p["n"])
                if p.get("b") and (key := (*ref(p), p.get("at", 0))) not in blocks:
                    blocks.add(key)
                    table = base64.b64decode(p["b"])
                    packed += sum(int.from_bytes(table[i + 16:i + 19], "big") - int.from_bytes(table[i + 19:i + 22], "big") for i in range(0, len(table), 22))
        return {"live": live, "older": older, "stored": stored, "messages": len(messages), "compressed": max(0, packed),
                "shared": max(0, live + older - stored - max(0, packed))}
