"""Daily copies of the file list on this computer, going back to one of them, and saving everything to a folder.

Going back restores the list, not lost bytes: files whose messages were already deleted from Telegram are reported.
"""

import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from contextlib import suppress
from pathlib import Path

from . import holes, retention
from .carrier import Gone
from .manifest import Node, content, ref, safe_name

EVERY = 86400
NAME = re.compile(r"^\d{4}-\d\d-\d\d \d{6}\.stow$")


class History:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest

    @property
    def folder(self) -> Path:
        return self.e.config.root / "lists"

    def rows(self) -> list[dict]:
        names = self.m.local("list_names", {})
        files = [f for f in self.folder.glob("*.stow") if NAME.match(f.name)] if self.folder.exists() else []
        return [{"name": f.name, "at": time.mktime(time.strptime(f.stem, "%Y-%m-%d %H%M%S")), "size": f.stat().st_size, "label": names.get(f.name, "")}
                for f in sorted(files, reverse=True)]

    async def tend(self) -> None:
        rows = self.rows()
        if not self.e.locked and self.e.config["list_backups"] and (not rows or time.time() - rows[0]["at"] >= EVERY):
            self.save()

    def save(self, always: bool = False, label: str = "") -> str | None:
        """Sealed when there is a vault, like the copy on Telegram. Skipped when nothing changed since the last one. A copy with a
        name stays until its name is taken away."""
        mark = hashlib.sha256(json.dumps(self.m.export()["nodes"]).encode()).hexdigest()
        if not (always or label) and mark == self.m.local("list_mark") and self.rows():
            return None
        self.folder.mkdir(exist_ok=True)
        at = time.time()
        while (f := self.folder / time.strftime("%Y-%m-%d %H%M%S.stow", time.localtime(at))).exists():
            at += 1
        tmp = f.with_suffix(".tmp")
        tmp.write_bytes(self.e._pack())
        tmp.replace(f)
        self.m.set_local("list_mark", mark)
        if label:
            self.m.set_local("list_names", self.m.local("list_names", {}) | {f.name: " ".join(label.split())[:60]})
        for old in [r for r in self.rows() if not r["label"]][max(1, self.e.config["list_backups"]):]:
            (self.folder / old["name"]).unlink(missing_ok=True)
        return f.name

    def forget(self, name: str) -> None:
        if not NAME.match(name):
            raise ValueError("There is no such copy.")
        (self.folder / name).unlink(missing_ok=True)
        self.m.set_local("list_names", {k: v for k, v in self.m.local("list_names", {}).items() if k != name})

    async def restore(self, name: str) -> dict:
        self.e._check_writable()
        if not NAME.match(name) or not (self.folder / name).exists():
            raise ValueError("That copy of the file list is no longer there.")
        foreign = self.e._foreign_vault
        try:
            data = self.e._unpack((self.folder / name).read_bytes())
        finally:
            self.e._foreign_vault = foreign
        if data is None:
            raise ValueError("That copy was sealed with a different vault.")
        self.save(always=True)  # so this step can be undone the same way
        used, unsure = self.m.live_refs(), defaultdict(set)  # purged here, but maybe not deleted on Telegram yet
        for n in data["nodes"]:
            for p in json.loads(n[5]) if not n[9] else ():
                if p.get("o") and ref(p) not in used:
                    unsure[p["c"]].add(p["m"])
        alive = set()
        for chat, ids in unsure.items() if not self.e.offline else ():
            ids = sorted(ids)
            for i in range(0, len(ids), 100):
                with suppress(Gone):
                    alive |= {(chat, m) for m in await self.e.carrier.exists(chat, ids[i:i + 100])}
        out = self.m.rewind(data, alive)
        self.e._reindex()
        self.e.log(f"The file list is back to {name[:10]}: {out['restored']} item(s) restored, {out['removed']} moved to the trash, "
                   f"{len(out['missing'])} no longer on Telegram.")
        return out | {"missing": out["missing"][:200], "missing_count": len(out["missing"])}

    def folder_as_of(self, path: str, when: float) -> dict:
        """Put a folder as it was at a moment next to the current one. It shares the stored bytes, so it is instant."""
        self.e._check_writable()
        folder = self.m.need(path)
        files = retention.as_of(self.m, folder, when)
        if not files:
            raise ValueError("Nothing from that time is kept for this folder.")
        parent = self.m.path_of(folder).rpartition("/")[0]
        home = self.m.need(parent or "/")
        name = self.m.free_name(home.id, safe_name(f"{folder.name or 'Everything'} {time.strftime('%Y-%m-%d %H.%M', time.localtime(when))}"))
        for rel, n in files:
            self.m.mkdirs(f"{parent}/{name}/{rel}".rpartition("/")[0])
            self.m.put(f"{parent}/{name}/{rel}", n.size, n.parts, n.mtime)
        self.e.log(f"{len(files)} file(s) as of {time.strftime('%Y-%m-%d %H:%M', time.localtime(when))} are in {parent}/{name}.")
        return {"path": f"{parent}/{name}", "files": len(files)}

    # ------------------------------------------------------------ everything to a folder

    async def export(self, path: str, target: str, transfer) -> dict:
        """Save files as ordinary files. Run it again to continue: what is already there is skipped."""
        top, root = self.m.need(path), Path(target).expanduser()
        if not root.is_absolute():
            raise ValueError("Give the full path of a folder.")
        drive = self.e.drive.mounted
        if drive and os.path.normcase(str(root)).startswith(os.path.normcase(drive)):
            raise ValueError("Choose a folder that is not on this drive.")
        todo, saved, skipped, failed = [], 0, 0, []

        def place(folder: Node, where: Path):
            used = set()
            for n in self.m.children(folder.id):
                name = safe_name(n.name) if sys.platform == "win32" else n.name.replace("/", "_")
                while name.casefold() in used:
                    name = "_" + name
                used.add(name.casefold())
                if n.is_dir:
                    place(n, where / name)
                else:
                    todo.append((n, where / name))
        place(top, root) if top.is_dir else todo.append((top, root / safe_name(top.name)))

        def same(n: Node, f: Path) -> bool:
            try:
                st = f.stat()
            except OSError:
                return False
            return st.st_size == n.size and abs(st.st_mtime - n.mtime) < 2.5
        here = await asyncio.to_thread(lambda: [same(n, f) for n, f in todo])
        await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
        need = sum(n.size for (n, _), ok in zip(todo, here, strict=True) if not ok)
        if shutil.disk_usage(root).free < need + (256 << 20):
            raise OSError(f"The folder needs {need / (1 << 30):.1f} GB of free space.")
        transfer.total = need
        for (n, f), ok in zip(todo, here, strict=True):
            if ok:
                skipped += 1
                continue
            begun = transfer.done
            tmp = f.with_name(f"{f.name}.{hashlib.sha256(repr(content(n)).encode()).hexdigest()[:8]}.partial")  # says whose start it is
            try:
                await asyncio.to_thread(f.parent.mkdir, parents=True, exist_ok=True)
                with open(tmp, "r+b" if tmp.exists() else "xb") as out:
                    at = min(out.seek(0, os.SEEK_END), n.size)
                    out.truncate(at)
                    out.seek(at)
                    writer = holes.Writer(out)
                    transfer.done += at
                    async for chunk in self.e.cargo.fetch(n.parts, at, n.size):
                        await self.e.gate(transfer)
                        await asyncio.to_thread(writer.write, chunk)
                        transfer.done += len(chunk)
                        self.e.emit()
                    writer.close()
                os.utime(tmp, (n.mtime, n.mtime))
                tmp.replace(f)
                saved += 1
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
                failed.append(self.m.path_of(n))
                transfer.done = begun + n.size
                self.e.fail(f"Could not save {n.name}", e)
        self.e.log(f"Saved {saved} file(s) to {root}, {skipped} were already there, {len(failed)} failed.", error=bool(failed))
        return {"saved": saved, "skipped": skipped, "failed": failed[:100]}
