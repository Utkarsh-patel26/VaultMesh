import itertools
import random

import pytest

from vaultmesh import sealing as S
from vaultmesh.clock import Clock
from vaultmesh.manifest import ROOT, Exists, Manifest, NotFound, WrongKind, safe_name


def part(m, c="hold", n=10):
    return {"c": c, "m": m, "n": n, "o": 1}


@pytest.fixture
def m():
    return Manifest(":memory:", "aaaaaaaa")


def tree(x):
    return sorted((x.path_of(n), n.kind, str(n.parts)) for n in x._query("dead=0"))


# ---------------------------------------------------------------- clock

def test_clock_is_monotonic_and_follows_others():
    a, b = Clock("aaaaaaaa", now=lambda: 1000), Clock("bbbbbbbb", now=lambda: 5)
    s = [a.tick() for _ in range(3)]
    assert s == sorted(set(s))
    b.observe(s[-1])
    assert b.tick() > s[-1]


# ---------------------------------------------------------------- sealing

@pytest.mark.parametrize("size", [1, 100, S.PAYLOAD - 1, S.PAYLOAD, S.PAYLOAD + 1, 3 * S.PAYLOAD + 7])
def test_frames_round_trip_and_padding(size):
    key, data = bytes(range(32)), random.Random(size).randbytes(size)
    s = S.Sealer(key)
    out = b"".join(s.feed(data[: size // 3]) + s.feed(data[size // 3:]) + s.finish())
    assert len(out) == s.stored == S.padded_size(S.sealed_size(size))
    o = S.Opener(key, s.salt, size)
    blocks = -(-size // S.PAYLOAD)
    assert b"".join(o.open(i, out[i * S.BLOCK:(i + 1) * S.BLOCK]) for i in range(blocks)) == data


def test_tampering_reordering_and_truncation_are_caught():
    key = bytes(32)
    s = S.Sealer(key)
    out = b"".join(s.feed(b"x" * (2 * S.PAYLOAD + 5)) + s.finish())
    o = S.Opener(key, s.salt, s.plain)
    flipped = bytearray(out[:S.BLOCK])
    flipped[9] ^= 1
    with pytest.raises(S.Tampered):
        o.open(0, bytes(flipped))
    with pytest.raises(S.Tampered):
        o.open(0, out[S.BLOCK:2 * S.BLOCK])
    with pytest.raises(S.Tampered):  # claiming the file ends after the first frame
        S.Opener(key, s.salt, S.PAYLOAD).open(0, out[:S.BLOCK])


def test_padding_never_breaks_the_telegram_limit():
    assert S.padded_size(S.sealed_size(1900 << 20)) < 2000 << 20


def test_vault_passphrase():
    v = S.wrap(b"k" * 32, "correct horse")
    assert S.unwrap(v, "correct horse") == b"k" * 32
    with pytest.raises(S.WrongPassphrase):
        S.unwrap(v, "wrong horse")
    with pytest.raises(ValueError):
        S.wrap(b"k" * 32, "short")


def test_blob():
    assert S.open_blob(b"k" * 32, S.seal_blob(b"k" * 32, b"hello" * 300000)) == b"hello" * 300000


# ---------------------------------------------------------------- tree

def test_basic_tree(m):
    m.mkdir("/Docs")
    m.put("/Docs/a.txt", 10, [part(1)])
    assert m.find("/docs/A.TXT").size == 10
    m.move("/Docs", "/Papers")
    assert m.path_of(m.find("/papers/a.txt")) == "/Papers/a.txt"
    m.move("/Papers", "/papers")  # case-only rename
    assert m.children(ROOT)[0].name == "papers"
    with pytest.raises(Exists):
        m.mkdir("/PAPERS")
    with pytest.raises(WrongKind):
        m.move("/papers", "/papers/inside")


def test_copy_shares_bytes_until_the_last_user_is_gone(m):
    m.put("/a", 10, [part(1)])
    m.copy("/a", "/b")
    m.remove("/a")
    assert m.empty_trash() == []
    m.remove("/b")
    assert [p["m"] for p in m.empty_trash()] == [1]


def test_overwrite_keeps_previous_version(m):
    m.put("/a.txt", 10, [part(1)])
    m.put("/a.txt", 20, [part(2)])
    (old,) = m.trash()
    assert old.parts[0]["m"] == 1
    assert m.path_of(m.restore(old.id)) == "/a (2).txt"


def test_restore_folder_as_a_unit(m):
    m.mkdirs("/x/y")
    m.put("/x/y/f", 1, [part(1)])
    m.put("/x/g", 1, [part(2)])
    m.remove("/x/g")
    m.remove("/x")
    assert [n.name for n in m.trash()] == ["x", "g"] or len(m.trash()) == 2
    m.restore(next(n.id for n in m.trash() if n.name == "x"))
    assert m.find("/x/y/f") and not m.find("/x/g")
    with pytest.raises(NotFound):
        m.restore("nope")


def test_expire_only_old(m):
    t = [1000.0]
    m._now = lambda: t[0]
    m.put("/a", 1, [part(1)])
    m.remove("/a")
    assert m.expire(before=1000) == []
    assert [p["m"] for p in m.expire(before=1001)] == [1]
    assert m.trash() == []


def test_names():
    assert safe_name('a<b>:"c"?.txt. ') == "a_b___c__.txt"
    assert safe_name("con.txt") == "_con.txt"
    assert safe_name("") == "unnamed"
    assert len(safe_name("x" * 400 + ".jpeg")) == 150


# ---------------------------------------------------------------- merging

def pair():
    a, b = Manifest(":memory:", "aaaaaaaa"), Manifest(":memory:", "bbbbbbbb")
    a.mkdirs("/d")
    a.put("/d/f", 1, [part(1)])
    b.merge(a.export())
    return a, b


def settle(*ms):
    for _ in range(6):
        for x, y in itertools.permutations(ms, 2):
            x.merge(y.export())
    states = [tree(x) for x in ms]
    assert all(s == states[0] for s in states)
    assert all(x.merge(y.export()) == (False, False) for x, y in itertools.permutations(ms, 2))
    return states[0]


def test_rename_here_edit_there(m):
    a, b = pair()
    a.move("/d", "/renamed")
    b.put("/d/new", 1, [part(2)])
    assert [p for p, *_ in settle(a, b)] == ["/renamed", "/renamed/f", "/renamed/new"]


def test_delete_folder_while_other_adds_to_it():
    a, b = pair()
    a.remove("/d")
    b.put("/d/new", 1, [part(2)])
    assert [p for p, *_ in settle(a, b)] == ["/d", "/d/new"]


def test_same_name_created_twice():
    a, b = pair()
    for x, i in ((a, 5), (b, 6)):
        x.mkdirs("/new/sub")
        x.put("/new/sub/same.txt", 1, [part(i)])
    got = [p for p, *_ in settle(a, b)]
    assert len([p for p in got if p.startswith("/new/sub/same")]) == 2
    assert got.count("/new/sub") == 1


def test_folders_moved_into_each_other():
    a, b = Manifest(":memory:", "aaaaaaaa"), Manifest(":memory:", "bbbbbbbb")
    a.mkdir("/p")
    a.mkdir("/q")
    b.merge(a.export())
    a.move("/p", "/q/p")
    b.move("/q", "/p/q")
    assert len(settle(a, b)) == 2


@pytest.mark.parametrize("seed", range(60))
def test_random_edits_always_converge_without_losing_files(seed):
    r = random.Random(seed)
    ms = [Manifest(":memory:", d * 8) for d in "abc"]
    n = itertools.count(1)
    for _ in range(60):
        x = r.choice(ms)
        nodes = [x.path_of(i) for i in x._query("dead=0 ORDER BY id")]
        dirs = ["/"] + [p for p in nodes if x.find(p).is_dir]
        op = r.random()
        try:
            if op < .3:
                x.mkdir(f"{r.choice(dirs)}/{r.choice('uvw')}")
            elif op < .6:
                x.put(f"{r.choice(dirs)}/{r.choice('xyz')}", 1, [part(next(n))])
            elif op < .75 and nodes:
                x.move(r.choice(nodes), f"{r.choice(dirs)}/{r.choice('uvwxyz')}")
            elif op < .85 and nodes:
                x.remove(r.choice(nodes))
            else:
                x.merge(r.choice([m for m in ms if m is not x]).export())
        except (Exists, WrongKind):
            pass
    before = {p["m"] for x in ms for i in x._query("purged=0") for p in i.parts}
    settle(*ms)
    after = {p["m"] for i in ms[0]._query("purged=0") for p in i.parts}
    assert after == before  # every version ever uploaded is still in the tree or the trash
