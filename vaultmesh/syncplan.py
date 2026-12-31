"""Three-way sync for complete scans of relative POSIX file paths."""

import unicodedata
from collections import defaultdict
from pathlib import PurePosixPath


class Stopped(ValueError):
    """Do not run any steps or advance the baseline."""


def _fold(path):
    return unicodedata.normalize("NFC", path).casefold()


def _valid(path):
    return (path and not path.startswith("/") and "\\" not in path and ":" not in path and "\0" not in path
            and all(p not in ("", ".", "..") and not p.endswith((" ", ".")) for p in path.split("/")))


def _identity(item):
    if item is None:
        return None
    size, stamp, mark = item
    return (size, mark) if mark else (size, stamp, mark)


def _scope(trees, folders):
    if folders is None:
        return trees
    roots = {p.rstrip("/") for p in folders}
    if any(not _valid(p) for p in roots):
        raise Stopped("Choose relative folder paths")
    prefixes = tuple(p + "/" for p in roots)
    return [{p: v for p, v in t.items() if p.startswith(prefixes)} for t in trees]


def _check(trees):
    names = {}
    directories = set()
    for tree in trees:
        for path in tree:
            if not _valid(path):
                raise Stopped("Invalid path")
            folded = _fold(path)
            if names.setdefault(folded, path) != path:
                raise Stopped("Resolve case or Unicode collisions before syncing")
            directories.update(_fold(str(parent)) for parent in PurePosixPath(path).parents)
    if names.keys() & directories:
        raise Stopped("Resolve the file and folder collision before syncing")
    return set(names) | directories


def _alternate(path, reserved):
    file = PurePosixPath(path)
    for n in range(1, 10001):
        name = str(file.with_name(f"{file.stem} (from the drive{'' if n == 1 else f' {n}'}){file.suffix}"))
        if _fold(name) not in reserved:
            reserved.add(_fold(name))
            return name
    raise Stopped("Too many conflicting names")


def plan(agreed, here, there, folders=None, sure=False):
    """Return ordered dicts. Conflict is a notice, followed by explicit preservation steps. `sure` allows many deletions."""
    agreed, here, there = _scope([agreed, here, there], folders)
    reserved = _check([agreed, here, there])
    for side, tree in (("here", here), ("there", there)):
        missing = agreed.keys() - tree.keys()
        if not sure and (len(missing) * 2 > len(agreed) > 10 or missing and len(missing) == len(agreed) > 1):
            raise Stopped(f"{len(missing)} of {len(agreed)} files are missing {'in the folder on this computer' if side == 'here' else 'on the drive'}. Nothing was deleted on the other side.")

    preserve, copies, deletions = [], [], {}
    for path in sorted(here.keys() | there.keys()):
        old, left, right = (_identity(t.get(path)) for t in (agreed, here, there))
        if left == right:
            continue
        if left is not None and right is not None and old not in (left, right):
            other = _alternate(path, reserved)
            preserve.extend([
                dict(op="conflict", path=path, alternate=other),
                dict(op="move", side="there", path=path, to=other),
                dict(op="copy", side="there", path=other, to="here"),
            ])
            copies.append(dict(op="copy", side="here", path=path, to="there"))
            continue
        if left is None or right is None:
            source = "there" if left is None else "here"
            if old == (right if left is None else left):
                deletions[source, path] = dict(op="delete", side=source, path=path)
                continue
        else:
            source = "there" if left == old else "here"
        copies.append(dict(op="copy", side=source, path=path, to="here" if source == "there" else "there"))

    # A move is safe only into an absent destination from a pending unchanged deletion.
    trees = {"here": here, "there": there}
    available = defaultdict(list)
    for side, path in deletions:
        item = trees[side][path]
        if item[2]:
            available[side, _identity(item)].append(path)
    writes = []
    for step in copies:
        path, dst = step["path"], step["to"]
        candidates = available[dst, _identity(trees[step["side"]][path])]
        if path not in trees[dst] and candidates:
            old = candidates.pop()
            del deletions[dst, old]
            writes.append(dict(op="move", side=dst, path=old, to=path))
        else:
            writes.append(step)
    return preserve + writes + list(deletions.values())
