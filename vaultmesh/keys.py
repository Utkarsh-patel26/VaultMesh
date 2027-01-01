"""Other keys than the vault passphrase: folders with a passphrase of their own, and Windows Hello or a security key as quicker
ways to open the vault.

A folder's key is random, wrapped with its passphrase and kept in the shared list as `vault:<folder id>`. Opened, it exists only in
memory. Contents are sealed again with it in the background, the way a replaced vault key works. Names and sizes stay in the file
list: the folder hides what is in the files, not that they exist.

Windows Hello keeps the vault key on this computer, readable only after its approval. Security keys are kept with the vault, so one
opens it on every computer. Neither replaces the passphrase."""

import asyncio
import base64
import secrets
import sys
import time

from . import fido, hello, sealing
from .cargo import Locked
from .manifest import content

LOCK_AFTER = 30  # minutes a folder stays open unused when the vault has no time of its own


class Aside:
    """A shelf that forgets: what was made from a protected file never reaches the disk."""

    def __init__(self):
        self._kept: dict[str, object] = {}

    def get(self, name: str):
        return self._kept.get(name)

    def put(self, name: str, value) -> None:
        self._kept[name] = value

    def clear(self) -> None:
        self._kept.clear()


class Keys:
    def __init__(self, engine):
        self.e, self.m = engine, engine.manifest
        self.open: dict[str, bytes] = {}  # folder -> its key
        self.aside = Aside()
        self.hello_there = False

    # ------------------------------------------------------------ folders

    def _records(self) -> dict[str, dict]:
        return self.m.shared_prefix("vault:")

    def key(self, key_id: str) -> bytes | None:
        return next((k for k in self.open.values() if sealing.key_id(k) == key_id), None)

    def owner(self, node, records: dict | None = None, seen: dict | None = None) -> str:
        """The nearest protected folder this is in, or nothing."""
        records = self._records() if records is None else records
        seen, way, at = {} if seen is None else seen, [], node
        if not records:
            return ""
        found = ""
        while at is not None and at.id != "root":
            if at.id in seen:
                found = seen[at.id]
                break
            way.append(at.id)
            if at.id in records and not records[at.id].get("off"):
                found = at.id
                break
            at = self.m.by_id(at.parent)
        seen.update(dict.fromkeys(way, found))
        return found

    def sealing_for(self, path: str) -> bytes | bool:
        """What a file stored at this path is sealed with: a folder's key, the vault (True) or nothing."""
        if records := self._records():
            at = path
            while at.count("/") > 1:
                at = at.rpartition("/")[0]
                if n := self.m.find(at):
                    if not (folder := self.owner(n, records)):
                        break
                    if folder not in self.open:
                        raise Locked(f"{self.m.path_of(self.m.by_id(folder))} is locked. Open it with its passphrase first.")
                    return self.open[folder]
        return self.e.config["seal_uploads"]

    def shelf(self, node):
        """Where results made from this file may be kept."""
        if not (folder := self.owner(node)):
            return self.e.shelf
        if folder not in self.open:
            raise Locked("This folder is locked. Open it with its passphrase first.")
        return self.aside

    def _folder(self, folder: str) -> dict:
        if (r := self._records().get(folder)) is None:
            raise ValueError("That folder has no passphrase of its own.")
        return r

    async def protect(self, path: str, passphrase: str) -> str:
        """Returns the recovery key."""
        self.e._check_writable()
        await self.e.pull()
        n, records = self.m.need(path), self._records()
        if not n.is_dir or n.id == "root":
            raise ValueError("Choose a folder.")
        if n.id in self.e.harbor.links():
            raise ValueError("A linked channel cannot be protected. Its messages are in Telegram as they are.")
        if self.owner(n, records) or any(c.id in records for c in self.m.subtree(n)):
            raise ValueError("A folder inside or around this one already has its own passphrase.")
        master = secrets.token_bytes(32)
        record = await asyncio.to_thread(sealing.wrap, master, passphrase)
        text, record["recovery"] = sealing.recovery_key(master)
        self.m.share(f"vault:{n.id}", record)
        self.open[n.id] = master
        inside = {c.id for c in self.m.subtree(n)}
        for i in inside:
            self.e.library._forget(i)
        self.e.shelf.clear()  # small pictures and subtitles of it; those of other files are made again
        self.e.cache.clear()
        self.e._changed()
        self.e._due["reseal"] = time.monotonic() + 1
        self.e.log(f"{path} has its own passphrase. Its files are sealed with it in the background.")
        return text

    async def unlock(self, folder: str, secret: str) -> None:
        record = self._folder(folder)
        try:
            master = await asyncio.to_thread(sealing.unwrap, record, secret)
        except sealing.WrongPassphrase:
            try:
                master = sealing.recover(record, secret)
            except sealing.WrongPassphrase:
                raise sealing.WrongPassphrase("That is not the passphrase of this folder.") from None
        self.open[folder] = master
        self.e.touched = time.monotonic()
        self.e._due["reseal"] = time.monotonic() + 5
        self.e.emit()

    async def change(self, folder: str, old: str, new: str) -> None:
        self.e._check_writable()
        await self.unlock(folder, old)
        fresh = await asyncio.to_thread(sealing.wrap, self.open[folder], new)
        self.m.share(f"vault:{folder}", fresh | {k: v for k, v in self._folder(folder).items() if k == "recovery"})
        self.e._changed()

    async def unprotect(self, folder: str, passphrase: str) -> None:
        """The files are sealed the ordinary way again. The key goes when nothing needs it any more."""
        self.e._check_writable()
        await self.unlock(folder, passphrase)
        self.m.share(f"vault:{folder}", self._folder(folder) | {"off": True})
        self.e._changed()

    def lock(self, folder: str = "") -> None:
        if self.e.resealing or self.e.outbox.items or any(t.state == "active" for t in self.e.transfers.values()):
            raise ValueError("Files are still moving. Lock the folder when they are done.")
        for i in [folder] if folder else list(self.open):
            self.open.pop(i, None)
        self.aside.clear()
        self.e.cache.clear()
        self.e.emit()

    def tend(self) -> None:
        """Lock what nobody used for a while."""
        idle = (self.e.config["lock_minutes"] or LOCK_AFTER) * 60
        if self.open and time.monotonic() - self.e.touched > idle:
            try:
                self.lock()
            except ValueError:
                pass

    def due(self) -> list[tuple]:
        """(file, key) for stored contents that should be sealed with another key, smallest first, trash included. The key is a
        folder's, or True for the vault, or False for none."""
        records, now = self._records(), (self.e._vault() or {}).get("id")
        folders = {r["id"]: i for i, r in records.items()}
        seen, done, out = {}, set(), []
        for n in self.m.stored():
            sealed = {p["k"] if "s" in p else "" for p in n.parts}
            folder = self.owner(n, records, seen)
            if folder:
                want = records[folder]["id"]
            elif sealed - {""} and (sealed & folders.keys() or now):
                want = now or ""
            else:
                continue
            if sealed == {want} or (mark := (folder, content(n))) in done:
                continue
            done.add(mark)
            if not all(p.get("o") for p in n.parts) or any(k and self.e._key(k) is None for k in sealed):
                continue  # only a link into a chat, or its folder is locked
            if folder and folder not in self.open or not folder and now and self.e.locked:
                continue
            out.append((n, self.open[folder] if folder else bool(now), folder))
        return sorted(out, key=lambda x: (x[0].size, x[0].id))

    def tidy(self) -> None:
        """Drop the keys of folders that are ordinary again, once no stored file needs them."""
        if off := {i: r["id"] for i, r in self._records().items() if r.get("off")}:
            used = {p.get("k") for n in self.m.stored() for p in n.parts}
            for i, key in off.items():
                if key not in used:
                    self.m.share(f"vault:{i}", None)
                    self.open.pop(i, None)
                    self.e._changed()

    def within(self, folder: str) -> set[str]:
        """Everything in the same protected folder, or in none."""
        records, seen = self._records(), {}
        return {n.id for n in self.m.stored() if self.owner(n, records, seen) == folder}

    # ------------------------------------------------------------ quicker ways into the vault

    def _vault(self) -> tuple[dict, bytes]:
        if not (vault := self.e._vault()) or self.e.locked:
            raise ValueError("Unlock the vault first.")
        return vault, self.e._master()

    async def look(self) -> None:
        self.hello_there = bool(await hello.available())

    async def hello_on(self) -> None:
        vault, master = self._vault()
        box = await hello.protect(master)
        if await hello.unprotect(box) != master:  # never offer a way in that was not seen working
            raise OSError("Windows Hello did not give the key back. Nothing was changed.")
        self.e.config.update(hello={"id": vault["id"], "box": base64.b64encode(box).decode()})
        self.e.log("Windows Hello can open the vault on this computer.")

    async def hello_open(self) -> None:
        kept, vault = self.e.config["hello"], self.e._vault()
        if not kept or not vault:
            raise ValueError("Windows Hello is not set up for this vault.")
        if kept["id"] != vault["id"]:
            raise ValueError("The vault has a new key since. Enter the passphrase, then set Windows Hello up again.")
        self._enter(await hello.unprotect(base64.b64decode(kept["box"])))

    def hello_off(self) -> None:
        self.e.config.update(hello=None)
        self.e.emit()

    async def fido_add(self, name: str) -> None:
        self.e._check_writable()
        vault, master = self._vault()
        row = await self._touch(fido.enroll, master)
        row |= {"id": secrets.token_hex(4), "name": name.strip()[:40] or "Security key", "at": int(time.time())}
        vault = self._vault()[0]  # it may have changed while somebody looked for the key
        self.m.share("vault", vault | {"keys": [*vault.get("keys", []), row]})
        self.e._changed()
        self.e.log(f"{row['name']} can open the vault on every computer.")

    async def fido_open(self) -> None:
        if not (rows := (self.e._vault() or {}).get("keys")):
            raise ValueError("No security key was added to this vault.")
        self._enter(await self._touch(fido.open_with, rows))

    def fido_drop(self, id: str) -> None:
        self.e._check_writable()
        vault, _ = self._vault()
        self.m.share("vault", vault | {"keys": [r for r in vault.get("keys", []) if r["id"] != id]})
        self.e._changed()

    @staticmethod
    async def _touch(work, what):
        try:
            return await asyncio.to_thread(work, what)
        except ImportError:
            raise ValueError("Security keys need the package fido2. Run: uv sync --all-extras") from None

    def _enter(self, master: bytes) -> None:
        if sealing.key_id(master) != (self.e._vault() or {}).get("id"):
            raise ValueError("That opens an earlier key of this vault. Enter the passphrase.")
        self.e._opened(master)
        self.e.spawn(self.e.exchange(), "Sync failed")

    # ------------------------------------------------------------ telling the interface

    def view(self) -> dict:
        kept, vault = self.e.config["hello"], self.e._vault() or {}
        rows = []
        for i, r in self._records().items():
            if (n := self.m.by_id(i)) and not n.dead:
                rows.append({"id": i, "path": self.m.path_of(n), "open": i in self.open, "off": bool(r.get("off"))})
        return {"folders": sorted(rows, key=lambda r: r["path"]), "windows": sys.platform == "win32",
                "hello": "on" if kept and kept["id"] == vault.get("id") else "off" if self.hello_there else "",
                "fido": [{"id": r["id"], "name": r["name"], "at": r["at"]} for r in vault.get("keys", [])]}
