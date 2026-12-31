"""A carrier that is a plain folder. It powers `vaultmesh --demo` and the test suite."""

import json
import mimetypes
import os
import time
from pathlib import Path

from ..sealing import BLOCK
from . import FOLDER_MARK, SNAPSHOT, Chat, Gone, Media


class LocalCarrier:
    def __init__(self, root: Path):
        self.root = root
        for chat, title in (("hold", "VaultMesh"), ("me", "Saved Messages")):
            self._make(chat, title, "saved" if chat == "me" else "channel")

    def _make(self, chat: str, title: str, kind: str, about: str = "") -> None:
        d = self.root / chat
        d.mkdir(parents=True, exist_ok=True)
        if not (d / "chat.json").exists():
            (d / "chat.json").write_text(json.dumps({"title": title, "kind": kind, "about": about}), "utf-8")

    def _next_id(self, chat: str) -> int:
        d = self.root / chat
        if not d.exists():
            raise Gone(f"Chat {chat} does not exist")
        i = max((int(p.stem) for p in d.glob("*.id")), default=0) + 1
        while True:
            try:
                os.close(os.open(d / f"{i}.id", os.O_CREAT | os.O_EXCL))
                return i
            except FileExistsError:
                i += 1

    async def put(self, chat, name, caption, size, chunks, progress=None):
        i = self._next_id(chat)
        tmp, sent = self.root / chat / f"{i}.tmp", 0
        try:
            with open(tmp, "wb") as f:
                async for c in chunks:
                    f.write(c)
                    sent += len(c)
                    if progress:
                        progress(sent)
            if size is not None and sent != size:
                raise OSError(f"Upload stopped at {sent} of {size} bytes")
            meta = {"name": name, "caption": caption() if callable(caption) else caption, "date": time.time()}
            (self.root / chat / f"{i}.json").write_text(json.dumps(meta), "utf-8")
            tmp.replace(self.root / chat / f"{i}.bin")
        finally:
            tmp.unlink(missing_ok=True)
        return i

    async def block(self, chat, msg, index):
        try:
            with open(self.root / chat / f"{msg}.bin", "rb") as f:
                f.seek(index * BLOCK)
                return f.read(BLOCK)
        except FileNotFoundError:
            raise Gone(f"Message {msg} was deleted") from None

    async def delete(self, chat, ids):
        for i in ids:
            for ext in ("bin", "json"):
                (self.root / chat / f"{i}.{ext}").unlink(missing_ok=True)

    async def forward(self, src, ids, dst):
        out = []
        for i in ids:
            p = self.root / src / f"{i}.bin"
            if not p.exists():
                out.append(None)
                continue
            n = self._next_id(dst)
            (self.root / dst / f"{n}.json").write_bytes(p.with_suffix(".json").read_bytes())
            (self.root / dst / f"{n}.bin").write_bytes(p.read_bytes())
            out.append(n)
        return out

    async def exists(self, chat, ids):
        if not (self.root / chat).exists():
            raise Gone(f"Chat {chat} does not exist")
        return {i for i in ids if (self.root / chat / f"{i}.bin").exists()}

    async def chats(self):
        out = []
        for d in sorted(self.root.iterdir()):
            if d.name != "hold" and (d / "chat.json").exists():
                c = json.loads((d / "chat.json").read_text("utf-8"))
                out.append(Chat(d.name, c["title"], c["kind"], True, True))
        return out

    async def create(self, title):
        n = 1
        while (self.root / f"c{n}").exists():
            n += 1
        self._make(f"c{n}", title, "channel", FOLDER_MARK)
        return f"c{n}"

    async def rename(self, chat, title):
        f = self.root / chat / "chat.json"
        f.write_text(json.dumps(json.loads(f.read_text("utf-8")) | {"title": title}), "utf-8")

    async def media(self, chat, after, only_files=False):
        for p in sorted((self.root / chat).glob("*.bin"), key=lambda p: int(p.stem)):
            if int(p.stem) > after:
                j = json.loads(p.with_suffix(".json").read_text("utf-8"))
                mime = mimetypes.guess_type(j["name"])[0] or "application/octet-stream"
                yield Media(int(p.stem), j["name"], p.stat().st_size, mime, j["date"], j["caption"])

    async def snapshots(self, after):
        return [m.id async for m in self.media("hold", after) if m.name == SNAPSHOT]

    async def pin(self, msg):
        pass

    async def devices(self):
        return [{"id": "0", "current": True, "app": "VaultMesh", "device": "This computer", "where": "", "active": time.time()}]

    async def end_device(self, device_id):
        raise ValueError("That device is no longer signed in.")

    async def close(self):
        pass
