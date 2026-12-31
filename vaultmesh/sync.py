"""Folders of this computer kept the same as folders on the drive, in both directions. `syncplan.py` decides, this carries it out.

What both sides last agreed on is kept per file: size and date here, fingerprint, and what was stored there. A file counts as changed
only against that. Nothing is lost on either side: what the drive replaces or deletes stays as a version or in its trash, and what leaves
this computer goes to a hidden folder for 30 days. A file changed on both sides is kept twice and listed as a conflict."""

import asyncio
import errno
import hashlib
import os
import shutil
import time
import uuid
from pathlib import Path, PurePosixPath

from . import chunks, holes, syncplan
from .backup import IGNORED, ONLINE_ONLY, Rules
from .cargo import EVEN_FROM, EVEN_KINDS, PART
from .manifest import content, fold

ASIDE = ".vaultmesh-removed"
TEMP = ".vaultmesh-part"
KEPT_DAYS = 30
SETTLE = 3
EVERY = 20
SMALL = 64 << 20        # up to here the drive's copy is downloaded to compare, when nothing else can tell
RULES = Rules([*IGNORED, ASIDE + "/", f"*{TEMP}"])


def _ignored(path: str) -> bool:
    segs = path.split("/")
    return any(RULES.skip("/".join(segs[:i + 1]), i < len(segs) - 1) for i in range(len(segs)))


def scan(top: Path) -> tuple[dict[str, tuple[int, int]], set[str]]:
    """Files as {path: (size, date in ns)}, and paths to leave alone this time. Raises if any folder cannot be read: its files
    would look deleted."""
    files, alone, now = {}, set(), time.time()

    def walk(folder: str, rel: str) -> None:
        for e in os.scandir(folder):
            path = f"{rel}/{e.name}" if rel else e.name
            if RULES.skip(path, e.is_dir(follow_symlinks=False)):
                continue
            if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                alone.add(path)
            elif e.is_dir():
                walk(e.path, path)
            else:
                st = os.stat(e.path)  # scandir's own numbers may be old on Windows
                files[path] = st.st_size, st.st_mtime_ns
                if not e.is_file() or getattr(st, "st_file_attributes", 0) & ONLINE_ONLY or 0 <= now - st.st_mtime < SETTLE or not syncplan._valid(path):
                    alone.add(path)
    walk(str(top), "")
    return files, alone


def _hash(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


async def _bytes(path: Path):
    f = await asyncio.to_thread(open, path, "rb")
    try:
        while data := await asyncio.to_thread(f.read, 1 << 20):
            yield data
    finally:
        f.close()


class Syncs:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest
        self.running: dict | None = None
        self._turn = asyncio.Lock()
        self._quiet: dict[str, tuple] = {}  # what both sides looked like when they were last the same
        self.conflicts = self.m.local("conflicts", [])

    # ------------------------------------------------------------ settings

    def rows(self) -> list[dict]:
        last = self.m.local("syncs", {})
        return [p | last.get(p["id"], {}) for p in self.e.config["syncs"]]

    def _pair(self, pair_id: str) -> dict:
        for p in self.e.config["syncs"]:
            if p["id"] == pair_id:
                return p
        raise ValueError("That folder is not synced any more.")

    def add(self, folder: str, to: str, folders: list[str] | None = None) -> dict:
        top = Path(folder).expanduser()
        if not top.is_absolute() or not top.is_dir():
            raise ValueError("That folder does not exist.")
        top = top.resolve()
        near = [Path(p["from"]) for p in self.e.config["syncs"]] + [self.e.config.root.resolve()]
        if self.e.drive.mounted and os.path.normcase(str(top)).startswith(os.path.normcase(self.e.drive.mounted)):
            raise ValueError("Choose a folder outside this drive.")
        if top == Path(top.anchor) or any(top == o or o in top.parents or top in o.parents for o in near):
            raise ValueError("That folder contains, or is inside, one that is used already.")
        node = self.m.find(to) or self.m.mkdirs(to)
        if not node.is_dir or node.id == self.m.find("/").id:
            raise ValueError("Choose a folder on the drive, not the whole drive.")
        path = self.m.path_of(node)
        if any(fold(path + "/").startswith(fold(p["to"] + "/")) or fold(p["to"] + "/").startswith(fold(path + "/")) for p in self.e.config["syncs"]):
            raise ValueError("That folder on the drive is synced already.")
        new = {"id": uuid.uuid4().hex[:8], "from": str(top), "to": path, "folders": folders}
        self.e.config.update(syncs=[*self.e.config["syncs"], new])
        self.e._due["sync"] = 0
        self.e.emit()
        return new

    def choose(self, pair_id: str, folders: list[str] | None) -> None:
        """Which folders of the drive are here. Leaving one out deletes nothing; taking it in again merges both sides."""
        pair = self._pair(pair_id)
        folders = None if folders is None else sorted({f.strip("/") for f in folders if f.strip("/")})
        agreed = self._agreed(pair_id)
        if folders is not None:
            agreed = {p: v for p, v in agreed.items() if any(p.startswith(f + "/") for f in folders)}
        self.m.set_local(f"sync:{pair_id}", agreed)
        self._quiet.pop(pair_id, None)
        self.e.config.update(syncs=[p | {"folders": folders} if p is pair else p for p in self.e.config["syncs"]])
        self.e._due["sync"] = 0

    def drop(self, pair_id: str) -> None:
        self.e.config.update(syncs=[p for p in self.e.config["syncs"] if p["id"] != pair_id])
        self.m.set_local(f"sync:{pair_id}", {})
        self._set_conflicts([c for c in self.conflicts if c["pair"] != pair_id])

    def _agreed(self, pair_id: str) -> dict:
        return self.m.local(f"sync:{pair_id}", {})

    def _set_conflicts(self, rows: list[dict]) -> None:
        self.conflicts = rows
        self.m.set_local("conflicts", rows)
        self.e.emit()

    # ------------------------------------------------------------ comparing

    def _there(self, pair: dict) -> dict:
        home = self.m.find(pair["to"])
        if home is None or not home.is_dir:
            return {}
        names, out = {home.id: ""}, {}
        for n in self.m.subtree(home)[1:]:
            names[n.id] = path = f"{names[n.parent]}/{n.name}".lstrip("/")
            if not n.is_dir:
                out[path] = n
        return out

    async def _same(self, file: Path, node) -> bool:
        """Whether a file here equals one on the drive that sync did not put there. Fingerprints of the blocks tell without a download."""
        if file.stat().st_size != node.size:
            return False
        if not node.size:
            return True
        if all("b" in p for p in node.parts):
            want = [(h, size) for p in node.parts for h, size, _ in chunks.rows(p)]
            even = node.size >= EVEN_FROM or file.suffix[1:].lower() in EVEN_KINDS
            got = [(await asyncio.to_thread(chunks.digest, b), len(b)) async for b in chunks.cut(_bytes(file), even, min(self.e.cargo.part_size or PART, PART))]
            if got == want:
                return True
        if node.size > SMALL:
            return False  # both are kept
        h = hashlib.sha256()
        async for c in self.e.read(node, 0, node.size):
            h.update(c)
        return h.hexdigest() == await asyncio.to_thread(_hash, file)

    # ------------------------------------------------------------ one round

    async def tend(self) -> None:
        if self._turn.locked() or self.e.locked or self.e.frozen or self.e.config["read_only"] or self.e.offline or not self.e.in_hours():
            return
        for pair in list(self.e.config["syncs"]):
            await self.run(pair["id"])

    async def run(self, pair_id: str, sure: bool = False) -> dict:
        async with self._turn:
            pair, problem, stopped, done = self._pair(pair_id), "", False, 0
            try:
                self.e._check_writable()
                done, problem = await self._round(pair, sure)
            except syncplan.Stopped as e:
                problem, stopped = str(e), True
            except OSError as e:
                problem = "The folder is not there right now." if e.errno == errno.ENOENT and not os.path.isdir(pair["from"]) else str(e) or type(e).__name__
            finally:
                self.running = None
            out = {"at": time.time(), "problem": problem, "stopped": stopped, "files": len(self._agreed(pair_id))}
            before = self.m.local("syncs", {})
            if done or problem and problem != before.get(pair_id, {}).get("problem"):
                self.e.log(f"Sync of {Path(pair['from']).name}: {done} change(s). {problem}".strip(), error=bool(problem))
            self.m.set_local("syncs", before | {pair_id: out})
            self.e.emit()
            return out

    async def _round(self, pair: dict, sure: bool) -> tuple[int, str]:
        top, agreed = Path(pair["from"]), self._agreed(pair["id"])
        if not top.is_dir():
            raise FileNotFoundError(errno.ENOENT, "missing", str(top))
        here, alone = await asyncio.to_thread(scan, top)
        nodes = self._there(pair)
        alone |= {p for p in nodes if _ignored(p) or not syncplan._valid(p)}
        look = (hash(frozenset(here.items())), hash(frozenset((p, n.stamp) for p, n in nodes.items())), str(pair["folders"]))
        if self._quiet.get(pair["id"]) == look and not alone and not sure:
            return 0, ""
        inside = (lambda p: True) if pair["folders"] is None else (lambda p: any(p.startswith(f + "/") for f in pair["folders"]))
        blocked, problem = {fold(p) for p in alone}, ""
        trees = {"agreed": {}, "here": {}, "there": {}}
        for p, a in agreed.items():
            if fold(p) not in blocked:
                trees["agreed"][p] = (a["size"], 0, a["hash"])
        for p, (size, mtime) in here.items():
            if fold(p) in blocked or not inside(p):
                continue
            a = agreed.get(p)
            if a and (a["size"], a["mtime"]) == (size, mtime):
                mark = a["hash"]
            else:
                try:
                    mark = await asyncio.to_thread(_hash, top / p)
                except OSError:  # open in another program: leave it out on both sides, or it would look deleted
                    blocked.add(fold(p))
                    problem = f"{p} is in use and waits."
                    trees["agreed"].pop(p, None)
                    continue
                if a and mark == a["hash"]:
                    agreed[p] = a | {"mtime": mtime}
            trees["here"][p] = (size, 0, mark)
        for p, n in nodes.items():
            if fold(p) in blocked or not inside(p):
                continue
            a = agreed.get(p)
            if a and (a["there"] == n.stamp or a["what"] == repr(content(n))):
                mark = a["hash"]
                agreed[p] = a | {"there": n.stamp}
            elif p in trees["here"] and (not a or trees["here"][p][2] != a["hash"]) and await self._same(top / p, n):
                mark = trees["here"][p][2]
            else:
                mark = f"drive {content(n)!r}"
            trees["there"][p] = (n.size, 0, mark)
        for p in trees["here"].keys() & trees["there"].keys():
            if trees["here"][p] == trees["there"][p]:
                agreed[p] = self._entry(here[p], trees["here"][p][2], nodes[p])
        for p in [p for p in agreed if p in trees["agreed"] and p not in here and p not in nodes]:
            del agreed[p]
            del trees["agreed"][p]
        self.m.set_local(f"sync:{pair['id']}", agreed)
        steps = syncplan.plan(trees["agreed"], trees["here"], trees["there"], pair["folders"], sure)
        total, done = sum(s["op"] != "conflict" for s in steps), 0
        home = pair["to"]
        small = [(f"{home}/{s['path']}", str(top / s["path"]), here[s["path"]][0], here[s["path"]][1] / 1e9) for s in steps
                 if s["op"] == "copy" and s["to"] == "there" and s["path"] in here]
        async with self.e.together(small):
            return await self._carry_out(pair, top, steps, here, nodes, agreed, trees, look, total, done, problem)

    async def _carry_out(self, pair, top, steps, here, nodes, agreed, trees, look, total, done, problem) -> tuple[int, str]:
        for i, s in enumerate(steps):
            self.running = {"id": pair["id"], "done": done, "total": total}
            self.e.emit()
            try:
                self.e._check_writable()
                if self.e.offline:
                    raise ConnectionError("No internet connection.")
                await self._step(pair, top, s, here, nodes, agreed, trees)
                done += s["op"] != "conflict"
            except (OSError, ValueError) as e:  # the rest may depend on it, so look again from the start next time
                problem = str(e) if isinstance(e, ValueError) else f"{s['path']}: {e.strerror or e}"
                break
            if i % 50 == 49:
                self.m.set_local(f"sync:{pair['id']}", agreed)
        self.m.set_local(f"sync:{pair['id']}", agreed)
        if not steps and not problem:
            self._quiet[pair["id"]] = look
            await asyncio.to_thread(self._clear, top)
        return done, problem

    @staticmethod
    def _entry(stat: tuple[int, int], mark: str, node) -> dict:
        return {"size": stat[0], "mtime": stat[1], "hash": mark, "there": node.stamp, "what": repr(content(node))}

    # ------------------------------------------------------------ carrying out

    @staticmethod
    def _check(top: Path, path: str, here: dict) -> Path:
        """The file is still what was compared. Otherwise a change made a moment ago would be lost."""
        full = top / path
        try:
            st = os.stat(full)
            now = st.st_size, st.st_mtime_ns
        except FileNotFoundError:
            now = None
        if now != here.get(path):
            raise ValueError(f"{path} changed just now. It is compared again.")
        return full

    def _check_node(self, pair: dict, path: str, nodes: dict):
        now, then = self.m.find(f"{pair['to']}/{path}"), nodes.get(path)
        if (now and now.stamp) != (then and then.stamp):
            raise ValueError(f"{path} changed on the drive just now. It is compared again.")
        return now

    def _aside(self, top: Path, path: str) -> None:
        """Out of the way, not deleted."""
        to = top / ASIDE / time.strftime("%Y-%m-%d") / path
        while to.exists():
            to = to.with_name(f"{to.stem} {uuid.uuid4().hex[:4]}{to.suffix}")
        to.parent.mkdir(parents=True, exist_ok=True)
        os.replace(top / path, to)
        folder = (top / path).parent
        while folder != top:
            try:
                folder.rmdir()  # only when empty
            except OSError:
                break
            folder = folder.parent

    @staticmethod
    def _clear(top: Path) -> None:
        for day in (top / ASIDE).glob("20??-??-??"):
            try:
                if time.time() - time.mktime(time.strptime(day.name, "%Y-%m-%d")) > KEPT_DAYS * 86400:
                    shutil.rmtree(day, ignore_errors=True)
            except ValueError:
                pass

    async def _step(self, pair, top, s, here, nodes, agreed, trees) -> None:
        path, home = s["path"], pair["to"]
        if s["op"] == "conflict":
            rows = [c for c in self.conflicts if (c["pair"], c["path"]) != (pair["id"], path)]
            self._set_conflicts([*rows, {"id": uuid.uuid4().hex[:8], "pair": pair["id"], "path": path, "other": s["alternate"], "at": time.time()}][-200:])
            return
        if s["op"] == "delete":
            if s["side"] == "here":
                self._check(top, path, here)
                await asyncio.to_thread(self._aside, top, path)
            else:
                self._check_node(pair, path, nodes)
                self.m.remove(f"{home}/{path}")
            agreed.pop(path, None)
        elif s["op"] == "move":
            to = s["to"]
            if s["side"] == "here":
                self._check(top, path, here)
                self._check(top, to, here)
                (top / to).parent.mkdir(parents=True, exist_ok=True)
                os.rename(top / path, top / to)
                here[to] = here.pop(path)
            else:
                self._check_node(pair, path, nodes)
                if self.m.find(f"{home}/{to}"):
                    raise ValueError(f"{to} appeared on the drive just now. It is compared again.")
                self.m.mkdirs(f"{home}/{to}".rpartition("/")[0])
                nodes[to] = self.m.move(f"{home}/{path}", f"{home}/{to}", overwrite=False)
                del nodes[path]
            agreed.pop(path, None)
            if to in here and to in nodes:
                agreed[to] = self._entry(here[to], trees[s["side"]][path][2], nodes[to])
        elif s["to"] == "there":
            full = self._check(top, path, here)
            self._check_node(pair, path, nodes)
            size, mtime = here[path]
            h = hashlib.sha256()

            async def source():
                async for c in _bytes(full):
                    h.update(c)
                    yield c
                self._check(top, path, here)
            nodes[path] = await self.e.receive(f"{home}/{path}", source(), size, mtime / 1e9, level=-1, background=True)
            agreed[path] = self._entry(here[path], h.hexdigest() if size else hashlib.sha256().hexdigest(), nodes[path])
        else:
            node = self._check_node(pair, path, nodes)
            await self._fetch(top, path, node, here)
            agreed[path] = self._entry(here[path], self._last, node)

    async def _fetch(self, top: Path, path: str, node, here: dict) -> None:
        full = top / path
        full.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(full.parent).free < node.size + (256 << 20):
            raise OSError(errno.ENOSPC, "There is not enough free space on this computer")
        tmp, h = full.with_name(f"{full.name}.{uuid.uuid4().hex[:6]}{TEMP}"), hashlib.sha256()
        try:
            with open(tmp, "xb") as f:
                writer = holes.Writer(f)
                async for c in self.e.read(node, 0, node.size):
                    h.update(c)
                    await asyncio.to_thread(writer.write, c)
                writer.close()
                f.flush()
                os.fsync(f.fileno())
            if tmp.stat().st_size != node.size:
                raise OSError(errno.EIO, "The download ended early")
            os.utime(tmp, (node.mtime, node.mtime))
            self._check(top, path, here)
            if path in here:  # the drive has these bytes as an earlier version, but that one may expire sooner
                await asyncio.to_thread(self._aside, top, path)
                full.parent.mkdir(parents=True, exist_ok=True)
            os.rename(tmp, full)
        finally:
            tmp.unlink(missing_ok=True)
        st = os.stat(full)
        here[path], self._last = (st.st_size, st.st_mtime_ns), h.hexdigest()

    # ------------------------------------------------------------ conflicts

    async def settle(self, conflict_id: str, keep: str) -> None:
        """`keep` is "mine", "drive" or "both". The other one goes to the trash of the drive and leaves this computer."""
        row = next((c for c in self.conflicts if c["id"] == conflict_id), None)
        if row is None or keep not in ("mine", "drive", "both"):
            raise ValueError("That conflict is settled already.")
        self.e._check_writable()
        home = self._pair(row["pair"])["to"]
        mine, other = f"{home}/{row['path']}", f"{home}/{row['other']}"
        if keep != "both":
            if not self.m.find(mine) or not self.m.find(other):
                raise ValueError("One of the two files was moved or deleted. Nothing was changed.")
            if keep == "drive":
                self.m.remove(mine)
                self.m.move(other, mine, overwrite=False)
            else:
                self.m.remove(other)
        self._set_conflicts([c for c in self.conflicts if c["id"] != conflict_id])
        self.e._due["sync"] = 0

    def view(self) -> dict:
        rows = []
        for c in self.conflicts:
            pair = next((p for p in self.e.config["syncs"] if p["id"] == c["pair"]), None)
            if not pair:
                continue
            files = {k: self.m.find(str(PurePosixPath(pair["to"]) / c[f])) for k, f in (("mine", "path"), ("drive", "other"))}
            rows.append(c | {k: n and {"path": self.m.path_of(n), "size": n.size, "mtime": n.mtime, "name": n.name} for k, n in files.items()})
        return {"rows": self.rows(), "running": self.running, "conflicts": rows}
