"""The manifest: which files exist, where they sit in the tree, and which messages hold their bytes.

Every node has a permanent id, so moving a folder with a million files changes one row. Every node
also carries the stamp of its last change, and merging two computers is "newest stamp wins, per node"
followed by a deterministic repair pass (see heal). No common ancestor is needed and the order in which
computers exchange snapshots does not matter.

Deleting marks a node dead but keeps its parts: that is the trash. Purging is a later, separate step.
"""

import hashlib
import json
import re
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import chunks, database, query
from .clock import Clock

ROOT = "root"
NS = uuid.UUID("5b0f8a52-7d0e-4b43-9d0b-6a7a5f1f0c11")
FORGET_AFTER = 180 * 86400
FORGOTTEN_AFTER = 90 * 86400
FORGOTTEN_SIZE = 50 << 20
COLUMNS = "id,parent,name,kind,size,parts,mtime,ctime,stamp,dead,batch,purged"


class ManifestError(Exception):
    """Base for tree errors; `status` is the HTTP status that describes it."""
    status = 400


class NotFound(ManifestError):
    status = 404


class Exists(ManifestError):
    status = 412


class NoParent(ManifestError):
    status = 409


class WrongKind(ManifestError):
    status = 405


@dataclass(slots=True)
class Node:
    id: str
    parent: str
    name: str
    kind: str
    size: int = 0
    parts: list = field(default_factory=list)
    mtime: float = 0
    ctime: float = 0
    stamp: str = ""
    dead: float = 0
    batch: str = ""
    purged: int = 0

    @property
    def is_dir(self) -> bool:
        return self.kind == "d"


def fold(name: str) -> str:
    return name.casefold()


def split(path: str) -> list[str]:
    out: list[str] = []
    for seg in path.replace("\\", "/").split("/"):
        if seg == "..":
            if out:
                out.pop()
        elif seg and seg != ".":
            out.append(seg)
    return out


_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def safe_name(text: str, fallback: str = "unnamed") -> str:
    """A name Windows accepts."""
    name = re.sub(r"\s+", " ", _BAD.sub("_", text or "")).strip().rstrip(". ")
    if _RESERVED.match(name):
        name = "_" + name
    if len(name) > 150:
        stem, ext = split_ext(name)
        name = stem[: 150 - len(ext[:12])] + ext[:12]
    return name or fallback


def split_ext(name: str) -> tuple[str, str]:
    i = name.rfind(".")
    return (name[:i], name[i:]) if i > 0 else (name, "")


def fixed_id(text: str) -> str:
    """Same text, same id, on every computer. Used for imports so they never duplicate."""
    return uuid.uuid5(NS, text).hex


def ref(part: dict) -> tuple[str, int]:
    return part["c"], part["m"]


def upload_id(part: dict) -> str:
    """Identifies the uploaded bytes themselves; survives being forwarded to another channel."""
    return part.get("u") or f"{part['c']}:{part['m']}"


def content(n: Node) -> tuple:
    """What was uploaded and in which order; equal for the same contents on every computer, also after forwarding."""
    return tuple((upload_id(p), p.get("at", 0), p["n"]) for p in n.parts)


def fingerprint(n: Node) -> tuple | None:
    """Equal for files with equal contents that were cut the same way. None when unknown."""
    if not all("h" in p or "b" in p for p in n.parts):
        return None
    if all("b" in p for p in n.parts):
        return "b", hashlib.sha256(b"".join(h + size.to_bytes(3, "big") for p in n.parts for h, size, _ in chunks.rows(p))).digest()
    return tuple((p.get("h"), p["n"]) for p in n.parts) if all("h" in p for p in n.parts) else None


class Manifest:
    def __init__(self, path: Path | str, device: str, now=time.time, key: str | None = None):
        self._now = now
        self.db = database.connect(path, key)
        self.db.execute("""
            PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS nodes(
              id TEXT PRIMARY KEY, parent TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
              size INTEGER NOT NULL, parts TEXT NOT NULL, mtime REAL NOT NULL, ctime REAL NOT NULL,
              stamp TEXT NOT NULL, dead REAL NOT NULL, batch TEXT NOT NULL, purged INTEGER NOT NULL,
              fold TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS by_place ON nodes(parent, fold) WHERE dead=0;
            CREATE INDEX IF NOT EXISTS by_batch ON nodes(batch) WHERE dead>0;
            CREATE TABLE IF NOT EXISTS shared(key TEXT PRIMARY KEY, value TEXT NOT NULL, stamp TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS opens(id TEXT PRIMARY KEY, n INTEGER NOT NULL, at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS local(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """).fetchall()
        last = self.db.execute(
            "SELECT max(s) FROM (SELECT max(stamp) s FROM nodes UNION ALL SELECT max(stamp) FROM shared)").fetchone()[0]
        self.clock = Clock(device, last or "")
        self.on_change = lambda: None
        self.lookup = None  # library.py: tags and contents, for search
        self._stats: dict | None = None
        self.version = 0  # changes whenever a node may have
        born = self._now()
        self._root = Node(ROOT, "", "", "d", mtime=born, ctime=born)

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------ plumbing

    def _node(self, row) -> Node | None:
        if row is None:
            return None
        n = Node(*row)
        n.parts = json.loads(n.parts)
        return n

    def _query(self, where: str, *args) -> list[Node]:
        return [self._node(r) for r in self.db.execute(f"SELECT {COLUMNS} FROM nodes WHERE {where}", args)]

    def _write(self, n: Node, stamp: str | None = None) -> Node:
        n.stamp = stamp or self.clock.tick()
        self.version += 1
        self.db.execute(
            "INSERT OR REPLACE INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (n.id, n.parent, n.name, n.kind, n.size, json.dumps(n.parts, separators=(",", ":")),
             n.mtime, n.ctime, n.stamp, n.dead, n.batch, n.purged, fold(n.name)))
        return n

    def _tx(self, quiet: bool = False):
        return _Transaction(self, quiet)

    def _touched(self) -> None:
        self._stats = None
        self.version += 1
        self.on_change()

    # ------------------------------------------------------------ lookup

    def by_id(self, node_id: str) -> Node | None:
        if node_id == ROOT:
            return self._root
        return self._node(self.db.execute(f"SELECT {COLUMNS} FROM nodes WHERE id=?", (node_id,)).fetchone())

    def child(self, parent: str, name: str) -> Node | None:
        return self._node(self.db.execute(
            f"SELECT {COLUMNS} FROM nodes WHERE parent=? AND fold=? AND dead=0", (parent, fold(name))).fetchone())

    def find(self, path: str) -> Node | None:
        node = self._root
        for seg in split(path):
            if not node.is_dir or (node := self.child(node.id, seg)) is None:
                return None
        return node

    def need(self, path: str) -> Node:
        if (n := self.find(path)) is None:
            raise NotFound(f"{path} does not exist.")
        return n

    def children(self, node_id: str) -> list[Node]:
        return self._query("parent=? AND dead=0 ORDER BY kind, fold", node_id)

    def details(self, node_id: str):
        """Directory entries without retrieving the block tables for every file."""
        return self.db.execute("SELECT name,fold,kind,size,mtime FROM nodes WHERE parent=? AND dead=0 ORDER BY kind,fold",
                               (node_id,))

    def tagged_children(self, node_id: str):
        for row in self.db.execute(
                f"SELECT {COLUMNS},(SELECT value FROM shared WHERE key='tag:' || nodes.id) "
                "FROM nodes WHERE parent=? AND dead=0 ORDER BY kind,fold", (node_id,)):
            yield self._node(row[:-1]), json.loads(row[-1]) if row[-1] else []

    def path_of(self, node: Node) -> str:
        segs = []
        seen = set()
        while node and node.id != ROOT and node.id not in seen:
            seen.add(node.id)
            segs.append(node.name)
            node = self.by_id(node.parent)
        return "/" + "/".join(reversed(segs))

    def top_of(self, node: Node) -> Node | None:
        """The first-level folder a node lives under (or is)."""
        while node and node.id != ROOT:
            if node.parent == ROOT:
                return node
            node = self.by_id(node.parent)
        return None

    def subtree(self, node: Node) -> list[Node]:
        out, queue = [node], [node] if node.is_dir else []
        while queue:
            for c in self.children(queue.pop().id):
                out.append(c)
                if c.is_dir:
                    queue.append(c)
        return out

    def files(self) -> list[Node]:
        return self._query("dead=0 AND kind='f'")

    def search(self, text: str, limit: int = 200) -> list[Node]:
        """Newest first. See query.py for the filters."""
        text, view = query.view_of(text)
        words, tests = query.parse(text, self.lookup)
        if view:
            return [n for n in self._viewed(view) if fold(words) in fold(n.name)
                    and (not tests or all(t(n, self.path_of(n)) for t in tests))][:limit]
        q = fold(words).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        found = self._query("dead=0 AND fold LIKE ? ESCAPE '\\' ORDER BY mtime DESC LIMIT ?", f"%{q}%", -1 if tests else limit)
        if tests:
            found = [n for n in found for p in (self.path_of(n),) if all(t(n, p) for t in tests)]
        return found[:limit]

    def opened(self, node_id: str) -> None:
        """Remembered on this computer only."""
        self.db.execute("INSERT INTO opens VALUES(?,1,?) ON CONFLICT(id) DO UPDATE SET n=n+1, at=excluded.at",
                        (node_id, self._now()))

    def _viewed(self, view: str) -> list[Node]:
        opens = {i: (n, at) for i, n, at in self.db.execute("SELECT id,n,at FROM opens")}
        if view == "forgotten":
            old = self._now() - FORGOTTEN_AFTER
            return [n for n in self._query("dead=0 AND kind='f' AND size>=? AND ctime<? ORDER BY size DESC", FORGOTTEN_SIZE, old)
                    if opens.get(n.id, (0, 0))[1] < old]
        got = [n for i in opens if (n := self.by_id(i)) and not n.dead]
        return sorted(got, key=lambda n: opens[n.id][::-1] if view == "recent" else opens[n.id], reverse=True)

    def stored(self) -> list[Node]:
        """Files whose bytes still exist, trash included."""
        return self._query("purged=0 AND parts<>'[]'")

    def biggest(self, limit: int = 50) -> list[Node]:
        return self._query("dead=0 AND kind='f' ORDER BY size DESC LIMIT ?", limit)

    def duplicates(self) -> list[list[Node]]:
        """Files with equal contents stored more than once, most wasteful first. Copies that already share
        their stored bytes count as one; files stored before fingerprints existed cannot be compared."""
        groups: dict[tuple, dict[tuple, Node]] = defaultdict(dict)
        for n in self._query("dead=0 AND kind='f' AND parts<>'[]' ORDER BY ctime, id"):
            if key := fingerprint(n):
                groups[key].setdefault(tuple(ref(p) for p in n.parts), n)
        out = [list(g.values()) for g in groups.values() if len(g) > 1]
        return sorted(out, key=lambda g: -g[0].size * (len(g) - 1))

    def share_parts(self, keep: Node, other: Node, only: set[str] | None = None) -> list[dict]:
        """Point every file stored as `other` at `keep`'s bytes, or those of them in `only`. Returns parts nothing needs any more."""
        was = content(other)
        with self._tx():
            for n in self._query("purged=0 AND kind='f' AND size=?", other.size):
                if content(n) == was and (only is None or n.id in only):
                    n.parts = keep.parts
                    self._write(n)
        return self.unused(other.parts)

    def stats(self) -> dict:
        if self._stats is None:
            f, d, b = self.db.execute("SELECT coalesce(sum(kind='f'),0), coalesce(sum(kind='d'),0), "
                                      "coalesce(sum(size),0) FROM nodes WHERE dead=0").fetchone()
            t = self.db.execute("SELECT count(*) FROM nodes WHERE dead>0 AND purged=0 AND kind='f'").fetchone()[0]
            self._stats = {"files": f, "folders": d, "bytes": b, "trashed": t}
        return self._stats

    def enlist(self) -> None:
        """Let other computers know that this one uses the list too."""
        if self.shared(f"device:{self.clock.device}") is None:
            self.share(f"device:{self.clock.device}", 1)

    def shared_with_others(self) -> bool:
        return bool(set(self.shared_prefix("device:")) - {self.clock.device})

    def stored_parts(self):
        for (parts,) in self.db.execute("SELECT parts FROM nodes WHERE purged=0 AND parts<>'[]'"):
            yield json.loads(parts)

    def live_refs(self) -> set[tuple[str, int]]:
        """Messages something still needs, trash included."""
        out = set()
        for parts in self.stored_parts():
            out.update(ref(p) for p in parts)
        return out

    def every_ref(self) -> set[tuple[str, int]]:
        """Every message this list ever knew, deleted files included."""
        return {ref(p) for (t,) in self.db.execute("SELECT parts FROM nodes WHERE parts<>'[]'") for p in json.loads(t)}

    # ------------------------------------------------------------ changes

    def _place(self, path: str) -> tuple[Node, str]:
        segs = split(path)
        if not segs:
            raise WrongKind("The top of the drive cannot be changed.")
        parent = self.find("/".join(segs[:-1]))
        if parent is None or not parent.is_dir:
            raise NoParent(f"The folder for {path} does not exist.")
        return parent, segs[-1]

    def mkdir(self, path: str) -> Node:
        parent, name = self._place(path)
        if self.child(parent.id, name):
            raise Exists(f"{path} already exists.")
        now = self._now()
        with self._tx():
            return self._write(Node(uuid.uuid4().hex, parent.id, name, "d", mtime=now, ctime=now))

    def mkdirs(self, path: str, fixed: str | None = None) -> Node:
        """Create a folder and its parents. With `fixed`, ids derive from it so computers agree."""
        node, done = self._root, ""
        for seg in split(path):
            done += "/" + seg
            nxt = self.child(node.id, seg)
            if nxt is None:
                now = self._now()
                nid = fixed_id(f"{fixed}{fold(done)}") if fixed else uuid.uuid4().hex
                if fixed and self.by_id(nid):  # was deleted or moved: start a fresh folder
                    nid = uuid.uuid4().hex
                with self._tx():
                    nxt = self._write(Node(nid, node.id, seg, "d", mtime=now, ctime=now))
            elif not nxt.is_dir:
                raise NoParent(f"{done} is a file.")
            node = nxt
        return node

    def put(self, path: str, size: int, parts: list, mtime: float | None = None, node_id: str | None = None) -> Node:
        """Create or replace a file. The replaced version goes to the trash."""
        parent, name = self._place(path)
        old = self.child(parent.id, name)
        if old and old.is_dir:
            raise WrongKind(f"{path} is a folder.")
        now = self._now()
        with self._tx():
            if old:
                if old.parts and old.parts != parts:
                    prev = f"{old.id}.{uuid.uuid4().hex[:12]}"  # the id says whose version it is
                    self._write(Node(prev, old.parent, old.name, "f", old.size, old.parts, old.mtime, old.ctime,
                                     dead=now, batch=prev))
                old.size, old.parts, old.mtime = size, parts, mtime or now
                return self._write(old)
            return self._write(Node(node_id or uuid.uuid4().hex, parent.id, name, "f", size, parts, mtime or now, now))

    def set_parts(self, node_id: str, before: list, after: list) -> bool:
        """Swap storage references, unless the file changed meanwhile."""
        n = self.by_id(node_id)
        if n is None or n.parts != before:
            return False
        n.parts = after
        with self._tx():
            self._write(n)
        return True

    def touch(self, path: str, mtime: float) -> Node:
        n = self.need(path)
        if n.id != ROOT:
            n.mtime = mtime
            with self._tx():
                self._write(n)
        return n

    def remove(self, path: str) -> Node:
        n = self.need(path)
        if n.id == ROOT:
            raise WrongKind("The top of the drive cannot be deleted.")
        with self._tx():
            self._bury(n, purged=0)
        return n

    def _bury(self, node: Node, purged: int) -> None:
        now = self._now()
        for n in self.subtree(node):
            n.dead, n.batch = now, node.id
            n.purged = 1 if purged or (not n.is_dir and not n.parts) else 0
            self._write(n)

    def lose(self, node: Node) -> None:
        """Drop a file whose bytes no longer exist; there is nothing to keep in the trash."""
        with self._tx():
            self._bury(node, purged=1)

    def move(self, src: str, dst: str, overwrite: bool = True) -> Node:
        n = self.need(src)
        parent, name = self._place(dst)
        if n.id == ROOT:
            raise WrongKind("The top of the drive cannot be moved.")
        up = parent
        while up and up.id != ROOT:
            if up.id == n.id:
                raise WrongKind("A folder cannot be moved into itself.")
            up = self.by_id(up.parent)
        there = self.child(parent.id, name)
        with self._tx():
            if there and there.id != n.id:
                if not overwrite:
                    raise Exists(f"{dst} already exists.")
                self._bury(there, purged=0)
            n.parent, n.name = parent.id, name
            return self._write(n)

    def copy(self, src: str, dst: str, overwrite: bool = True) -> Node:
        """Copies share the stored bytes, so they cost nothing."""
        n = self.need(src)
        parent, name = self._place(dst)
        items = self.subtree(n)
        if n.id == ROOT or any(i.id == parent.id for i in items):
            raise WrongKind("A folder cannot be copied into itself.")
        there = self.child(parent.id, name)
        if there and there.id == n.id:
            raise WrongKind("Source and destination are the same.")
        with self._tx():
            if there:
                if not overwrite:
                    raise Exists(f"{dst} already exists.")
                self._bury(there, purged=0)
            ids = {i.id: uuid.uuid4().hex for i in items}
            now, source = self._now(), n.id
            for i in items:
                top = i.id == source
                i.parent, i.name = (parent.id, name) if top else (ids[i.parent], i.name)
                i.id, i.ctime = ids[i.id], now
                self._write(i)
            return self.by_id(ids[source])

    def free_name(self, parent: str, name: str, taken: Callable[[str], bool] = lambda name: False) -> str:
        """`taken` tells about names promised to files that are still on their way."""
        if not self.child(parent, name) and not taken(name):
            return name
        stem, ext = split_ext(name)
        i = 2
        while self.child(parent, f"{stem} ({i}){ext}") or taken(f"{stem} ({i}){ext}"):
            i += 1
        return f"{stem} ({i}){ext}"

    # ------------------------------------------------------------ trash

    def trash(self) -> list[Node]:
        return self._query("dead>0 AND purged=0 AND batch=id ORDER BY dead DESC LIMIT 1000")

    def versions(self, node_id: str) -> list[Node]:
        """Earlier contents of a file, newest first. They live in the trash and expire with it."""
        head = node_id + "."
        return self._query("dead>0 AND purged=0 AND substr(id,1,?)=? AND instr(substr(id,?),'.')=0 ORDER BY dead DESC, stamp DESC",
                           len(head), head, len(head) + 1)

    def revert(self, node_id: str, version_id: str) -> Node:
        """Bring an earlier version back. The current contents become a version themselves."""
        old = next((v for v in self.versions(node_id) if v.id == version_id), None)
        n = self.by_id(node_id)
        if old is None or n is None or n.dead:
            raise NotFound("That version is no longer available.")
        with self._tx():
            back = self.put(self.path_of(n), old.size, old.parts, old.mtime)
            old.purged = 1  # its bytes are in use again, so the trash must not offer them twice
            self._write(old)
        return back

    def restore(self, node_id: str) -> Node:
        top = self.by_id(node_id)
        if top is None or not top.dead or top.purged or top.batch != top.id:
            raise NotFound("That item is no longer in the trash.")
        with self._tx():
            home = self.by_id(top.parent)
            place = top.parent if home and not home.dead and home.is_dir else ROOT
            name = self.free_name(place, top.name)
            for n in self._query("batch=? AND dead>0 AND purged=0", top.id):
                if n.id == top.id:
                    n.parent, n.name = place, name
                n.dead, n.batch = 0, ""
                self._write(n)
        return self.by_id(top.id)

    def expire(self, before: float) -> list[dict]:
        """Purge trash older than `before`. Returns parts that nothing references any more."""
        old = self._query("dead>0 AND purged=0 AND dead<?", before)
        return self._purge(old)

    def empty_trash(self, node_id: str | None = None) -> list[dict]:
        return self._purge(self._query("dead>0 AND purged=0" + (" AND batch=?" if node_id else ""),
                                       *([node_id] if node_id else [])))

    def trashed(self) -> list[Node]:
        return self._query("dead>0 AND purged=0")

    def purge(self, nodes: list[Node]) -> list[dict]:
        return self._purge(nodes)

    def _purge(self, nodes: list[Node]) -> list[dict]:
        gone = [p for n in nodes for p in n.parts]
        if nodes:
            with self._tx():
                for n in nodes:
                    n.purged = 1  # parts stay listed so a stale snapshot is not mistaken for new work
                    self._write(n)
        self.db.execute("DELETE FROM nodes WHERE dead>0 AND purged=1 AND dead<?", (self._now() - FORGET_AFTER,))
        return self.unused(gone)

    def unused(self, parts: list[dict]) -> list[dict]:
        if not parts:
            return []
        used = self.live_refs()
        return list({ref(p): p for p in parts if ref(p) not in used}.values())

    def rewind(self, data: dict, alive: set = frozenset()) -> dict:
        """Make the tree look as it did in an earlier export. What came later goes to the trash, replaced contents become
        versions, and everything counts as a new change, so other computers follow. A file whose bytes were deleted
        since is left as it is now and reported. `alive` are messages that still exist although nothing here uses them."""
        if not str(data.get("format")).endswith("-manifest") or data.get("v") not in (1, 2):
            raise ValueError("This copy was written by an incompatible version.")
        then = {n.id: n for n in map(self._node, data["nodes"]) if not n.dead}
        used, missing = self.live_refs() | alive, []
        now_at = {upload_id(p): p for n in self.stored() for p in n.parts}  # the same bytes may be in another message by now
        for n in then.values():
            n.parts = [p | {k: q[k] for k in ("c", "m", "o", "u") if k in q} if ref(p) not in used and (q := now_at.get(upload_id(p))) else p for p in n.parts]
        for n in list(then.values()):
            if any(p.get("o") and ref(p) not in used for p in n.parts):
                missing.append(n.name)
                del then[n.id]
        restored = 0
        with self._tx():
            lost = {n.id for n in map(self._node, data["nodes"]) if not n.dead} - set(then)
            later = {n.id: n for n in self._query("dead=0") if n.id not in then and n.id not in lost}
            tops = [n for n in later.values() if n.parent not in later]
            for n in tops:
                self._bury(n, purged=0)
            for n in then.values():
                cur = self.by_id(n.id)
                if cur and not cur.dead and (cur.parent, cur.name, cur.size, cur.parts, cur.mtime) == (n.parent, n.name, n.size, n.parts, n.mtime):
                    continue
                if cur and not cur.purged and cur.parts and cur.parts != n.parts:  # also when it was just put in the trash
                    prev, now = f"{cur.id}.{uuid.uuid4().hex[:12]}", self._now()
                    self._write(Node(prev, cur.parent, cur.name, "f", cur.size, cur.parts, cur.mtime, cur.ctime, dead=now, batch=prev))
                n.dead, n.batch, n.purged = 0, "", 0
                self._write(n)
                restored += 1
            self._heal()
        return {"restored": restored, "removed": len(tops), "missing": missing}

    # ------------------------------------------------------------ settings that travel, and ones that do not

    def shared(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM shared WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def shared_prefix(self, prefix: str) -> dict:
        if prefix.endswith(":"):  # use the key index even with many tags or playback positions
            return {k[len(prefix):]: json.loads(v) for k, v in self.db.execute(
                "SELECT key,value FROM shared WHERE key>=? AND key<?", (prefix, prefix[:-1] + ";")) if v != "null"}
        return {k[len(prefix):]: json.loads(v) for k, v in self.db.execute(
            "SELECT key,value FROM shared WHERE substr(key,1,?)=?", (len(prefix), prefix)) if v != "null"}

    def share(self, key: str, value) -> None:
        with self._tx():
            self.db.execute("INSERT OR REPLACE INTO shared VALUES(?,?,?)", (key, json.dumps(value), self.clock.tick()))

    def local(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM local WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_local(self, key: str, value) -> None:
        self.db.execute("INSERT OR REPLACE INTO local VALUES(?,?)", (key, json.dumps(value)))

    def wipe(self) -> None:
        self.db.execute("DELETE FROM nodes; DELETE FROM shared; DELETE FROM local; DELETE FROM opens;")
        self.version += 1
        self._stats = None

    # ------------------------------------------------------------ exchange with other computers

    def export(self) -> dict:
        rows = [list(r) for r in self.db.execute(f"SELECT {COLUMNS} FROM nodes ORDER BY id")]
        # Version 2: parts may be pieces of a message. Older programs must refuse the list, not misread it.
        return {"format": "vaultmesh-manifest", "v": 2 if any('"at":' in r[5] for r in rows) else 1,
                "nodes": rows,
                "shared": [list(r) for r in self.db.execute("SELECT key,value,stamp FROM shared ORDER BY key")]}

    def merge(self, other: dict) -> tuple[bool, bool]:
        """Fold in another computer's snapshot. Returns (we changed, they are missing something)."""
        if not str(other.get("format")).endswith("-manifest") or other.get("v") not in (1, 2):
            raise ValueError("This snapshot was written by an incompatible version.")
        changed = behind = False
        outvoted: list[Node] = []
        with self._tx(quiet=True):
            for table, rows, at in (("nodes", other["nodes"], 8), ("shared", other["shared"], 2)):
                key = "id" if table == "nodes" else "key"
                mine = dict(self.db.execute(f"SELECT {key},stamp FROM {table}"))
                for r in rows:
                    have = mine.pop(r[0], "")
                    if table == "nodes" and have and have != r[at] and r[3] == "f":
                        ours = self.by_id(r[0])
                        loser = ours if r[at] > have else self._node(r)
                        if not loser.purged and loser.parts:
                            outvoted.append(loser)
                    if r[at] > have:
                        self.clock.observe(r[at])
                        if table == "nodes":
                            self.db.execute("INSERT OR REPLACE INTO nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                            (*r, fold(r[2])))
                        else:
                            self.db.execute("INSERT OR REPLACE INTO shared VALUES(?,?,?)", r)
                        changed = True
                    elif r[at] < have:
                        behind = True
                behind = behind or bool(mine)
            if outvoted and self._rescue(outvoted):
                changed = behind = True
            if changed and self._heal():
                behind = True
        if changed:
            self._stats = None
        return changed, behind

    def _rescue(self, outvoted: list[Node]) -> bool:
        """Both computers replaced the same file: the version that lost goes to the trash. A version
        is only new work if its upload is unknown here, including among purged items."""
        known = {content(n) for n in self._query("parts<>'[]'")}
        saved = False
        for n in outvoted:
            if content(n) in known:
                continue
            known.add(content(n))
            ids = [upload_id(p) + (f"@{p['at']}" if "at" in p else "") for p in n.parts]
            nid = f"{n.id}.{fixed_id('outvoted:' + ','.join(ids))}"
            self._write(Node(nid, n.parent, n.name, "f", n.size, n.parts, n.mtime, n.ctime,
                             dead=self._now(), batch=nid))
            saved = True
        return saved

    def _heal(self) -> bool:
        """Repair what independent edits can break. Decisions depend only on merged data, so every
        computer reaches the same result on its own."""
        fixed = False
        rows = {r[0]: Node(*r) for r in self.db.execute(f"SELECT {COLUMNS} FROM nodes")}
        for n in rows.values():
            n.parts = json.loads(n.parts)

        def save(n: Node) -> None:
            nonlocal fixed
            fixed = True
            self._write(n)

        # Something was added to a folder that another computer deleted: the folder comes back.
        for n in list(rows.values()):
            while not n.dead and n.parent != ROOT:
                up = rows.get(n.parent)
                if up is None or not up.is_dir:
                    n.parent = ROOT
                    save(n)
                    break
                if up.dead:
                    up.dead, up.batch, up.purged = 0, "", 0
                    save(up)
                n = up
                if n.parent == ROOT:
                    break
                if n.id in self._chain(rows, n):
                    break
        # Two folders were moved into each other: the later move is undone to the top level.
        for n in sorted((x for x in rows.values() if not x.dead and x.is_dir), key=lambda x: x.id):
            loop = self._chain(rows, n)
            if n.id in loop:
                last = max((rows[i] for i in loop), key=lambda x: (x.stamp, x.id))
                last.parent = ROOT
                save(last)
        # Same name in the same place: folders merge, files keep both copies.
        while True:
            places = defaultdict(list)
            for n in rows.values():
                if not n.dead:
                    places[n.parent, fold(n.name)].append(n)
            clashes = [sorted(g, key=lambda x: (x.kind, x.id)) for g in places.values() if len(g) > 1]
            if not clashes:
                return fixed
            for keep, *rest in clashes:
                for n in rest:
                    if n.is_dir and keep.is_dir:
                        for c in rows.values():
                            if c.parent == n.id and not c.dead:
                                c.parent = keep.id
                                save(c)
                        n.dead, n.batch, n.purged = self._now(), n.id, 1
                    elif n.parts and n.parts == keep.parts:
                        n.dead, n.batch, n.purged = self._now(), n.id, 1
                    else:
                        stem, ext = split_ext(n.name)
                        n.name = f"{stem} (conflict {n.id[:6]}){ext}"
                    save(n)

    @staticmethod
    def _chain(rows: dict, n: Node) -> list[str]:
        """Ids met walking up from n; contains n itself only when it sits in a loop."""
        out: list[str] = []
        cur = rows.get(n.parent)
        while cur is not None and cur.id not in out:
            out.append(cur.id)
            if cur.id == n.id:
                break
            cur = rows.get(cur.parent)
        return out


class _Transaction:
    def __init__(self, m: Manifest, quiet: bool):
        self.m = m
        self.quiet = quiet

    def __enter__(self):
        self.nested = self.m.db.in_transaction
        if not self.nested:
            self.m.db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc, *_):
        if self.nested:
            return
        self.m.db.execute("ROLLBACK" if exc else "COMMIT")
        self.m.version += 1
        if not exc and not self.quiet:
            self.m._touched()
