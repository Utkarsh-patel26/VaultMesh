"""Putting the file list together again from the stored messages, for when every copy of the list is lost.

A plain file that fits one message says everything in its caption. Every other upload ends with a recipe (chunks.py): the
path and all the parts, sealed together with the data. What cannot come back: names given after the upload, sealed files
from before recipes existed, and files whose every block was stored already.
"""

import json
import re

from . import chunks, sealing
from .cargo import Cargo
from .carrier import HOLD_MARK, MARK, Media
from .sealing import BLOCK

NOTE = re.compile(r"^(?P<path>/?.+)\npart (?P<i>\d+)(?:/(?P<n>\d+))?(?P<list> list)?(?:, (?P<size>\d+) bytes, (?P<mtime>\d+))? " + re.escape(MARK) + "$", re.S)
OLD = re.compile(r"^(?P<path>/.+) " + re.escape(MARK) + "$", re.S)


def described(f: Media, chat: str, masters: list[bytes]) -> dict | None:
    """What a caption tells: {part, path, i, n, list, mtime}. None when the message is not a stored file we can read."""
    if not f.caption.endswith(MARK) or HOLD_MARK in f.caption:
        return None
    part = {"c": chat, "m": f.id, "n": f.size, "o": 1}
    if m := NOTE.match(f.caption):
        return {"part": part | {"w": f.size}, "path": m["path"], "i": int(m["i"]), "n": int(m["n"] or 0), "list": bool(m["list"]),
                "mtime": float(m["mtime"] or f.date)}
    if m := OLD.match(f.caption):
        return {"part": part, "path": m["path"], "i": 1, "n": 1, "list": False, "mtime": f.date}
    note = f.caption.removesuffix(MARK).strip().removeprefix("s:")
    for master in masters if f.caption.startswith("s:") else ():
        if raw := sealing.open_note(master, note):
            about = json.loads(raw)
            w = int(about["w"])
            return {"part": part | {"w": w, "n": w, "s": about["s"], "k": sealing.key_id(master), "u": about["u"]}, "path": "",
                    "i": 0, "n": 0, "list": bool(about["r"]), "mtime": f.date}
    return None


async def recipe(cargo: Cargo, part: dict) -> dict | None:
    size = part["w"]
    whole = {k: v for k, v in part.items() if k != "b"}

    async def tail(n: int) -> bytes:
        return b"".join([c async for c in cargo._message(whole, max(0, size - n), size)])
    end = await tail(min(size, BLOCK // 4))
    need = chunks.recipe_size(end)
    if not need or need > size:
        return None
    return chunks.read_recipe((end if need <= len(end) else await tail(need))[-need:])


async def files(cargo: Cargo, chat: str, masters: list[bytes], known: set, report=lambda n: None):
    """Yield (path, size, parts, mtime) for every file of a chat whose messages are not in `known`, oldest first."""
    parts: dict[str, dict[int, dict]] = {}  # old uploads in several messages
    seen = 0
    async for f in cargo.carrier.media(chat, 0):
        seen += 1
        if seen % 100 == 0:
            report(seen)
        if (chat, f.id) in known or (d := described(f, chat, masters)) is None:
            continue
        if d["list"]:
            if (r := await recipe(cargo, d["part"])) is None:
                continue
            for one in r.get("files") or [r]:  # one recipe for many small files, or for one
                own = [p | ({"c": chat, "m": f.id} if not p["m"] else {}) for p in one["parts"]]
                for p in own:
                    if p["m"] == f.id:
                        p["w"] = d["part"]["w"]
                yield one["path"], one["size"], own, one["mtime"]
        elif d["path"] and d["n"] == 1:
            yield d["path"], f.size, [d["part"]], d["mtime"]
        elif d["path"] and d["n"]:
            group = parts.setdefault(d["path"], {})
            group[d["i"]] = d["part"]
            if len(group) == d["n"]:
                ordered = [parts.pop(d["path"])[i] for i in sorted(group)]
                yield d["path"], sum(p["n"] for p in ordered), ordered, d["mtime"]
