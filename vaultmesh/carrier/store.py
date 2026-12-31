"""Blob storage with one durable SQLite catalogue shared by all local writers."""

import asyncio
import json
import mimetypes
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import closing, suppress
from pathlib import Path
from typing import Protocol

from ..sealing import BLOCK
from . import SNAPSHOT, Chat, Gone, Media


class Blobs(Protocol):
    async def write(self, name: str, chunks: AsyncIterator[bytes]) -> None: ...
    async def read(self, name: str, offset: int, length: int) -> bytes: ...
    async def delete(self, name: str) -> None: ...
    async def list(self) -> set[str]: ...


class StoreCarrier:
    def __init__(self, blobs: Blobs, catalogue: Path):
        self.blobs = blobs
        self.catalogue = catalogue
        with closing(sqlite3.connect(catalogue)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS chats(chat TEXT PRIMARY KEY, title TEXT);
                INSERT OR IGNORE INTO chats VALUES ('hold','VaultMesh'), ('me','Saved Messages');
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT, blob TEXT UNIQUE,
                    name TEXT, size INTEGER, date REAL, caption TEXT);
                CREATE INDEX IF NOT EXISTS by_chat ON messages(chat,id);
            """)

    async def _sql(self, query, *values):
        def run():
            with closing(sqlite3.connect(self.catalogue)) as db, db:
                return db.execute(query, values).fetchall()
        return await asyncio.to_thread(run)

    async def _check(self, chat):
        if not await self._sql("SELECT 1 FROM chats WHERE chat=?", chat):
            raise Gone("Chat no longer exists")

    async def put(self, chat, name, caption, size, chunks, progress=None):
        await self._check(chat)
        blob = uuid.uuid4().hex
        sent = 0
        finished = False

        async def stream():
            nonlocal sent, finished
            async for chunk in chunks:
                yield chunk
                sent += len(chunk)
                if progress:
                    progress(sent)
            finished = True

        try:
            await self.blobs.write(blob, stream())
            if not finished or (size is not None and sent != size):
                raise OSError(f"Upload stopped at {sent} of {size} bytes")
            label = caption() if callable(caption) else caption
            # Commit synchronously so cancellation cannot delete an already indexed blob.
            row = (chat, blob, name, sent, time.time(), label)
            with closing(sqlite3.connect(self.catalogue)) as db, db:
                msg = db.execute("INSERT INTO messages VALUES(NULL,?,?,?,?,?,?)", row).lastrowid
        except BaseException:
            await asyncio.shield(self.blobs.delete(blob))
            raise
        with suppress(OSError):  # only needed when the catalogue is lost
            await self._note(msg, *row)
        return msg

    async def _note(self, msg, *row):
        """Keep the catalogue entry next to the data as well, so recover() can put the catalogue together again."""
        title = (await self._sql("SELECT title FROM chats WHERE chat=?", row[0]))[0][0]

        async def once():
            yield json.dumps([msg, *row, title]).encode()
        await self.blobs.write(row[1] + ".json", once())

    async def recover(self):
        """Fill an empty catalogue from what is stored. Returns how many messages came back."""
        if await self._sql("SELECT 1 FROM messages LIMIT 1"):
            return 0
        present, found = await self.blobs.list(), 0
        for name in sorted(n for n in present if n.endswith(".json") and n[:-5] in present):
            try:
                msg, chat, blob, label, size, date, caption, title = json.loads(await self.blobs.read(name, 0, 1 << 16))
            except (ValueError, OSError):
                continue
            await self._sql("INSERT OR IGNORE INTO chats VALUES(?,?)", chat, title)
            await self._sql("INSERT OR IGNORE INTO messages VALUES(?,?,?,?,?,?,?)", msg, chat, blob, label, size, date, caption)
            found += 1
        return found

    async def _message(self, chat, msg):
        rows = await self._sql("SELECT blob,size,name,caption FROM messages WHERE chat=? AND id=?", chat, msg)
        if not rows:
            raise Gone("Message no longer exists")
        return rows[0]

    async def block(self, chat, msg, index):
        blob, size, *_ = await self._message(chat, msg)
        start = index * BLOCK
        if start < 0:
            raise ValueError("Negative block")
        try:
            data = await self.blobs.read(blob, start, BLOCK)
        except FileNotFoundError:
            raise Gone("Message no longer exists") from None
        if len(data) != max(0, min(BLOCK, size - start)):
            raise OSError("Incomplete block. Retry the download.")
        return data

    async def delete(self, chat, ids):
        for msg in ids:
            try:
                blob, *_ = await self._message(chat, msg)
            except Gone:
                continue
            await self.blobs.delete(blob)
            await self.blobs.delete(blob + ".json")
            await self._sql("DELETE FROM messages WHERE chat=? AND id=?", chat, msg)

    async def _chunks(self, chat, msg, size):
        for i in range(max(1, (size + BLOCK - 1) // BLOCK)):
            yield await self.block(chat, msg, i)

    async def forward(self, src, ids, dst):
        out = []
        await self._check(dst)
        for msg in ids:
            try:
                _, size, name, caption = await self._message(src, msg)
                out.append(await self.put(dst, name, caption, size, self._chunks(src, msg, size)))
            except Gone:
                out.append(None)
        return out

    async def exists(self, chat, ids):
        await self._check(chat)
        present = await self.blobs.list()
        rows = await self._sql("SELECT id,blob FROM messages WHERE chat=?", chat)
        return {msg for msg, blob in rows if blob in present}.intersection(ids)

    async def chats(self):
        return [Chat(chat, title, "saved" if chat == "me" else "channel", True, True)
                for chat, title in await self._sql("SELECT * FROM chats WHERE chat!='hold' ORDER BY chat")]

    async def create(self, title):
        chat = f"c{uuid.uuid4().int}"
        await self._sql("INSERT INTO chats VALUES(?,?)", chat, title)
        return chat

    async def rename(self, chat, title):
        await self._check(chat)
        await self._sql("UPDATE chats SET title=? WHERE chat=?", title, chat)

    async def media(self, chat, after, only_files=False):
        rows = await self._sql("SELECT * FROM messages WHERE chat=? AND id>? ORDER BY id", chat, after)
        present = await self.blobs.list()
        for msg, _, blob, name, size, date, caption in rows:
            if blob in present:
                mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
                yield Media(msg, name, size, mime, date, caption)

    async def snapshots(self, after):
        return [m.id async for m in self.media("hold", after) if m.name == SNAPSHOT]

    async def devices(self):
        return [dict(id="0", current=True, app="VaultMesh", device="This computer", where="", active=time.time())]

    async def end_device(self, device_id):
        raise ValueError("That device is no longer signed in.")

    async def pin(self, msg):
        pass

    async def close(self):
        pass
