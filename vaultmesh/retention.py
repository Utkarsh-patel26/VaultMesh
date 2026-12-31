"""How long deleted files and earlier versions stay. Rules belong to folders and travel with the file list:
"keep:<id>" = {folder, days, version_days, versions, thin}. The rule of the closest folder counts."""

import time
from collections import defaultdict

from .manifest import Manifest, Node, fold

DAY = 86400
THIN_AFTER = 7               # days during which every version stays
FOREVER = 36500


def clean(folder: str, days: int, version_days: int, versions: int = 0, thin: bool = False) -> dict:
    return {"folder": "/" + folder.strip("/"), "days": min(FOREVER, max(0, int(days))),
            "version_days": min(FOREVER, max(0, int(version_days))), "versions": min(10000, max(0, int(versions))), "thin": bool(thin)}


def rule_for(path: str, rules: list[dict], usual: int) -> dict:
    here = fold(path) + "/"
    fits = [r for r in rules if here.startswith(fold(r["folder"]).rstrip("/") + "/")]
    return max(fits, key=lambda r: len(r["folder"])) if fits else {"days": usual, "version_days": usual, "versions": 0, "thin": False}


def is_version(n: Node) -> bool:
    return "." in n.id and n.batch == n.id


def due(m: Manifest, usual: int, now: float | None = None) -> list[Node]:
    """What the rules no longer keep."""
    now, rules = now or time.time(), list(m.shared_prefix("keep:").values())
    out, versions = [], defaultdict(list)
    for n in m.trashed():
        if is_version(n):
            versions[n.id.rsplit(".", 1)[0]].append(n)
            continue
        if n.dead < now - rule_for(m.path_of(n), rules, usual)["days"] * DAY:
            out.append(n)
    for group in versions.values():
        group.sort(key=lambda n: -n.dead)
        rule, days = rule_for(m.path_of(group[0]), rules, usual), set()
        for i, n in enumerate(group):
            age = (now - n.dead) / DAY
            slot = int(n.dead // DAY) if age < 30 else int(n.dead // (7 * DAY)) + 10**6
            crowded = rule["thin"] and age > THIN_AFTER and slot in days
            days.add(slot)
            if age > rule["version_days"] or rule["versions"] and i >= rule["versions"] or crowded:
                out.append(n)
    return out


def as_of(m: Manifest, folder: Node, when: float) -> list[tuple[str, Node]]:
    """(path below the folder, contents) of every file as it was at a moment, as far as it is still kept."""
    top, out, versions = m.path_of(folder), [], defaultdict(list)
    for n in m.stored():
        if is_version(n) and n.dead > when:
            versions[n.id.rsplit(".", 1)[0]].append(n)
    for n in m.stored():
        if is_version(n) or n.ctime > when or n.dead and n.dead <= when:
            continue
        path = m.path_of(n)
        if fold(path).startswith(fold(top).rstrip("/") + "/"):
            out.append((path[len(top.rstrip("/")) + 1:], min(versions[n.id], key=lambda v: v.dead) if versions[n.id] else n))
    return sorted(out, key=lambda x: x[0])
