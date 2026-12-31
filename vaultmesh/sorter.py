"""Sorting files into folders by themselves. A rule "sort:<id>" = {folder, kind, pattern, to}: files that lie directly in
`folder` and match go to `to`, where {kind} {year} {month} {ext} are filled in."""

import re
import time

from .harbor import category
from .manifest import Manifest, split_ext

SETTLE = 60  # seconds, so a program that just saved the file still finds it


def clean(folder: str, to: str, kind: str = "", pattern: str = "") -> dict:
    if len(pattern) > 200:
        raise ValueError("That pattern is too long.")
    try:
        re.compile(pattern)
        to.format(kind="", year="", month="", ext="")
    except re.error as e:
        raise ValueError(f"That pattern is not valid: {e}.") from None
    except (KeyError, ValueError, IndexError):
        raise ValueError("Use only {kind}, {year}, {month} and {ext} in the target folder.") from None
    if not to.strip("/ "):
        raise ValueError("Give the folder the files should go to.")
    return {"folder": "/" + folder.strip("/"), "to": "/" + to.strip("/"), "kind": kind, "pattern": pattern}


def run(m: Manifest, now: float | None = None) -> int:
    now, moved = now or time.time(), 0
    for rule in m.shared_prefix("sort:").values():
        home = m.find(rule["folder"])
        for n in m.children(home.id) if home and home.is_dir else ():
            kind = category(n.name, "")
            if n.is_dir or n.ctime > now - SETTLE or rule["kind"] and kind != rule["kind"] or not re.search(rule["pattern"], n.name, re.I):
                continue
            day = time.localtime(n.mtime)
            to = rule["to"].format(kind=kind, year=day.tm_year, month=f"{day.tm_mon:02}", ext=split_ext(n.name)[1].lstrip(".").lower() or "none")
            target = m.mkdirs(to)
            if target.id != home.id:
                m.move(m.path_of(n), f"{m.path_of(target).rstrip('/')}/{m.free_name(target.id, n.name)}", overwrite=False)
                moved += 1
    return moved
