from vaultmesh.replicas import migrate, read, repair, write

STORES = {
    "a": dict(speed=90, errors=0, free=100, domain="x"),
    "b": dict(speed=100, errors=0, free=100, domain="x"),
    "c": dict(speed=80, errors=0, free=100),
    "d": dict(speed=500, errors=5, free=10),
}


def test_choose():
    assert read(STORES, ["a", "b", "c", "d"], ["a"]) == ["b", "c", "d"]
    assert write(STORES, ["a"], 11, 2) == ["c"]
    assert repair(STORES, ["a", "c"], 11, 2, bad=["a"])["destinations"] == ["b"]
    assert repair(STORES, ["a"], 11, 2, bad=["a"])["shortfall"] == 2


def test_retire():
    plan = migrate(STORES, ["a", "b"], 20, 2, ["a"])
    assert plan["destinations"] == ["c"] and not plan["can_retire"]
    assert migrate(STORES, ["a", "b", "c"], 20, 2, ["a"])["can_retire"] == ["a"]
    assert migrate(STORES, ["a"], 200, 2, ["a"])["shortfall"] == 2
