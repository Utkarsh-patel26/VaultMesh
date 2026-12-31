"""Everything that connects the drive with the rest of the Telegram account:
folders that are channels, imports from chats, and noticing what was deleted on Telegram."""

import re
import time
from collections import defaultdict

from .carrier import MARK, Gone
from .manifest import ROOT, Manifest, Node, fixed_id, ref, safe_name

IMPORTS = "/Telegram"
CATEGORIES = {
    "Photos": "jpg jpeg png gif webp bmp heic heif tif tiff svg ico raw cr2 nef dng psd",
    "Videos": "mp4 mkv avi mov wmv flv webm m4v 3gp ts mts m2ts mpg mpeg vob",
    "Music": "mp3 wav flac aac ogg oga opus m4a wma aif aiff mid midi",
    "Documents": "pdf doc docx xls xlsx xlsm ppt pptx txt rtf odt ods odp csv epub mobi azw3 md json xml html srt ass",
    "Programs": "exe msi msix appx apk xapk aab dmg pkg deb rpm appimage bat cmd ps1 jar sh",
    "Archives": "zip rar 7z tar gz tgz bz2 xz zst iso img cab",
}
_BY_EXT = {e: c for c, exts in CATEGORIES.items() for e in exts.split()}
_BY_MIME = [(r"^image/", "Photos"), (r"^video/", "Videos"), (r"^audio/", "Music"),
            (r"pdf|msword|officedocument|^text/", "Documents"), (r"zip|rar|7z|compressed|tar", "Archives")]


def category(name: str, mime: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return _BY_EXT.get(ext) or next((c for rx, c in _BY_MIME if re.search(rx, mime)), "Other")


class Harbor:
    def __init__(self, manifest: Manifest, engine):
        self.m, self.e = manifest, engine

    # ------------------------------------------------------------ folders that are channels

    def links(self) -> dict[str, dict]:
        """Folder id -> {chat, title, made, opaque}"""
        return self.m.shared_prefix("link:")

    async def chat_for(self, path: str) -> str:
        """Where a new file at `path` is stored."""
        parent = path.rsplit("/", 1)[0]
        node = self.m.find(parent) if parent else None
        top = self.m.top_of(node) if node else None
        if top is None:
            return "hold"
        if link := self.links().get(top.id):
            return link["chat"]
        if self.e.config["folder_channels"] and self.m.path_of(top) != IMPORTS:
            return await self._give_channel(top)
        return "hold"

    async def _give_channel(self, top: Node) -> str:
        opaque = self.e.has_vault
        title = fixed_id(top.id)[:12] if opaque else top.name
        # Reserve before awaiting so two uploads into a new folder do not create two channels.
        async with self.e.channel_lock:
            if link := self.links().get(top.id):
                return link["chat"]
            chat = await self.e.carrier.create(title)
            self.m.share(f"link:{top.id}", {"chat": chat, "title": title, "made": True, "opaque": opaque})
        self.e.log(f"Created a private channel for the folder {top.name}.")
        return chat

    def link(self, chat: str, title: str) -> Node:
        if any(v["chat"] == chat for v in self.links().values()):
            raise ValueError("That channel is already a folder.")
        node = self.m.mkdir("/" + self.m.free_name(ROOT, safe_name(title, "Channel")))
        self.m.share(f"link:{node.id}", {"chat": chat, "title": title, "made": False, "opaque": False})
        return node

    def unlink(self, folder_id: str) -> None:
        """The channel stays on Telegram and stored files keep working; new files go to the main channel."""
        self.m.share(f"link:{folder_id}", None)

    async def tend_folders(self) -> None:
        if self.e.config["folder_channels"]:
            for n in self.m.children(ROOT):
                if n.is_dir and self.m.path_of(n) != IMPORTS:
                    await self._give_channel(n)
        links = {k: v for k, v in self.links().items() if (n := self.m.by_id(k)) and not n.dead}
        if not links:
            return
        titles = {c.chat: c.title for c in await self.e.carrier.chats()}
        for fid, link in links.items():
            if link["chat"] not in titles:
                self.e.log(f"The channel \"{link['title']}\" is not in your chat list. Its folder is left as it is.")
                continue
            await self._match_names(fid, link, titles[link["chat"]])
            await self._gather(fid, link["chat"])
            await self._arrivals(fid, link)

    async def _match_names(self, fid: str, link: dict, title: str) -> None:
        folder = self.m.by_id(fid)
        if link["opaque"]:
            return
        if title != link["title"]:  # renamed on Telegram
            name = safe_name(title, "Channel")
            if name != folder.name and not self.m.child(ROOT, name):
                self.m.move(self.m.path_of(folder), "/" + name)
            self.m.share(f"link:{fid}", link | {"title": title})
        elif link["made"] and folder.name != safe_name(link["title"], "Channel"):  # renamed on the drive
            await self.e.carrier.rename(link["chat"], folder.name)
            self.m.share(f"link:{fid}", link | {"title": folder.name})

    async def _gather(self, fid: str, chat: str) -> None:
        """Files moved into a channel folder are forwarded to its channel; nothing is uploaded again."""
        away: dict[str, dict[int, set]] = defaultdict(lambda: defaultdict(set))  # chat -> message -> files using it
        for n in self.m.subtree(self.m.by_id(fid)):
            for p in n.parts:
                if p["c"] != chat and p.get("o") and ":" not in p["c"]:  # what is in another storage stays there
                    away[p["c"]][p["m"]].add(n.id)
        for src, users in away.items():
            items = list(users.items())
            for k in range(0, len(items), 100):
                batch = items[k:k + 100]
                new = await self.e.carrier.forward(src, [m for m, _ in batch], chat)
                for (was, nodes), msg in zip(batch, new, strict=True):
                    if msg is None:
                        continue
                    here, there, used = {"c": src, "m": was, "o": 1}, {"c": chat, "m": msg, "o": 1}, False
                    for nid in nodes:
                        node = self.m.by_id(nid)
                        after = [p | there if ref(p) == ref(here) else p for p in node.parts] if node else []
                        used |= bool(node) and after != node.parts and self.m.set_parts(nid, node.parts, after)
                    self.e.discard([here] if used else [there], delay=600 if used else 0)

    async def _arrivals(self, fid: str, link: dict) -> None:
        """Files sent to the channel from a phone appear in the folder."""
        chat = link["chat"]
        cursor = top = self.m.local(f"cursor:{chat}", 0)
        added = 0
        async for f in self.e.carrier.media(chat, cursor):
            top = max(top, f.id)
            nid = fixed_id(f"{chat}:{f.id}")
            if f.caption.endswith(MARK) or self.m.by_id(nid):
                continue
            name = self.m.free_name(fid, safe_name(f.name, f"file_{f.id}"))
            self.m.put(f"{self.m.path_of(self.m.by_id(fid))}/{name}", f.size,
                       [{"c": chat, "m": f.id, "n": f.size}], f.date, nid)
            added += 1
        self.m.set_local(f"cursor:{chat}", top)
        if added:
            self.e.log(f"{added} new file(s) from the channel \"{link['title']}\".")

    # ------------------------------------------------------------ imports

    def sources(self) -> dict[str, dict]:
        return self.m.shared_prefix("import:")

    async def run_imports(self, report=lambda title, n: None) -> int:
        """Point the drive at files already in the chosen chats. The messages themselves are never touched."""
        total = 0
        for chat, src in self.sources().items():
            base = f"{IMPORTS}/{safe_name(src['title'], 'Chat')}"
            cursor = top = self.m.local(f"cursor:{chat}", 0)
            added = 0
            report(src["title"], 0)
            try:
                async for f in self.e.carrier.media(chat, cursor, only_files=True):
                    top = max(top, f.id)
                    nid = fixed_id(f"{chat}:{f.id}")
                    if f.caption.endswith(MARK) or self.m.by_id(nid):
                        continue
                    folder = self.m.mkdirs(f"{base}/{category(f.name, f.mime)}", fixed=chat)
                    name = self.m.free_name(folder.id, safe_name(f.name, f"file_{f.id}"))
                    self.m.put(f"{self.m.path_of(folder)}/{name}", f.size,
                               [{"c": chat, "m": f.id, "n": f.size}], f.date, nid)
                    added += 1
                    report(src["title"], added)
            except Gone as e:
                self.e.log(f"Skipped \"{src['title']}\": {e}")
                continue
            self.m.set_local(f"cursor:{chat}", top)
            total += added
        self.m.set_local("imported_at", time.time())
        return total

    # ------------------------------------------------------------ deletions made on Telegram

    async def notice_deletions(self) -> list[str]:
        """Drop files whose messages are gone. If most of a chat vanishes at once, change nothing."""
        where = defaultdict(lambda: defaultdict(set))
        for n in self.m.files():
            for p in n.parts:
                where[p["c"]][p["m"]].add(n.id)
        dropped = []
        for chat, msgs in where.items():
            ids = list(msgs)
            alive: set[int] = set()
            try:
                for i in range(0, len(ids), 100):
                    alive |= await self.e.carrier.exists(chat, ids[i:i + 100])
            except Gone as e:
                self.e.log(f"Could not check a chat: {e}")
                continue
            missing = [m for m in ids if m not in alive]
            if ":" in chat and len(missing) == len(ids):
                continue  # an empty disk at the same place, more likely than every file deleted
            if len(missing) > 10 and len(missing) * 2 > len(ids):
                self.e.log(f"{len(missing)} of {len(ids)} stored messages look missing in one chat. "
                           "Nothing was removed from the drive; check that chat on Telegram.")
                continue
            if self.e.fleet:
                missing = [m for m in missing if not await self.e.fleet.heal((chat, m))]
            self.e.cargo.index.drop({(chat, m) for m in missing})
            for nid in {n for m in missing for n in msgs[m]}:
                node = self.m.by_id(nid)
                if node and not node.dead and any(p["c"] == chat and p["m"] in missing for p in node.parts):
                    dropped.append(self.m.path_of(node))
                    self.m.lose(node)
                    self.e.discard(self.m.unused(node.parts))
        if dropped:
            self.e.log(f"{len(dropped)} file(s) were deleted on Telegram and left the drive.")
        return dropped
