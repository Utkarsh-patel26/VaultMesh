import random

import pytest

from vaultmesh.syncplan import Stopped, plan


def entry(text):
    return len(text), 0, text


def apply(steps, left, right, root=None):
    trees = {"here": left, "there": right}
    for step in steps:
        if step["op"] == "conflict":
            continue
        side, path = step["side"], step["path"]
        src = trees[side]
        if step["op"] == "move":
            assert step["to"] not in src
            src[step["to"]] = src.pop(path)
            if root:
                (root / side / path).rename(root / side / step["to"])
        elif step["op"] == "copy":
            trees[step["to"]][path] = src[path]
            if root:
                (root / step["to"] / path).write_bytes((root / side / path).read_bytes())
        else:
            assert step["op"] == "delete"
            del src[path]
            if root:
                (root / side / path).unlink()


def test_histories():
    rng = random.Random(987)
    base = {}
    for n in range(1000):
        if n % 10 == 0:
            base = {str(i): entry(str(i)) for i in range(12)}
        a, b = base.copy(), base.copy()
        for t in (a, b):
            for _ in range(rng.randrange(8)):
                p, q = str(rng.randrange(16)), str(rng.randrange(16))
                if rng.random() < 0.5:
                    t[p] = entry(str(rng.randrange(25)))
                elif p in t:
                    v = t.pop(p)
                    if rng.random() < 0.5:
                        t[q] = v
        required = {v for t in (a, b) for p, v in t.items() if base.get(p) != v}
        required.update(v for p, v in a.items() if b.get(p) == v)
        if any(2 * len(base.keys() - t.keys()) > len(base) > 10 or not base.keys() & t.keys() and len(base) > 1 for t in (a, b)):
            with pytest.raises(Stopped):
                plan(base, a, b)
            continue
        steps = plan(base, a, b)
        assert steps == plan(base, a, b)
        apply(steps, a, b)
        assert a == b and required <= set(a.values())
        assert plan(a, a, b) == []
        base = a


def test_disk(tmp_path):
    base = dict.fromkeys(["old", "edit", "conflict", "delete", "keep", "same"], entry("original"))
    a = base | {"edit": entry("new"), "conflict": entry("left")}
    a["new"] = a.pop("old")
    del a["delete"]
    b = base | {"conflict": entry("right")}
    del b["edit"]
    for side, tree in (("here", a), ("there", b)):
        (tmp_path / side).mkdir()
        for p, v in tree.items():
            (tmp_path / side / p).write_text(v[2])
    steps = plan(base, a, b)
    assert {s["op"] for s in steps} == {"move", "copy", "delete", "conflict"}
    apply(steps, a, b, tmp_path)
    assert a == b and "delete" not in b and b["edit"] == entry("new")
    for folder in tmp_path.iterdir():
        assert {p.name: entry(p.read_text()) for p in folder.iterdir()} == a


def test_scope():
    base = dict.fromkeys(["a/one", "a/two", "ab/out"], entry("x"))
    assert plan(base, {}, base, []) == []
    assert plan(base, {"ab/out": entry("x")}, base, ["ab"]) == []
    with pytest.raises(Stopped):
        plan(base, {"ab/out": entry("x")}, base, ["a"])
    with pytest.raises(Stopped):
        plan({}, {"a": entry("a")}, {"A": entry("b")})
