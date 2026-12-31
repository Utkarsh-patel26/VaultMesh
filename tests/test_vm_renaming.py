from datetime import date

from vaultmesh.renaming import preview


def test_names():
    rows = preview(["a.txt", "B.txt"], dict(kind="replace", find="a", replace="b"))
    assert all(r["conflict"] for r in rows)
    assert preview(["a"], dict(kind="case", case="upper"), ["b"])[0]["new"] == "A"
    assert preview(["a"], dict(kind="replace", find="a", replace=".."))[0]["conflict"]


def test_prefix():
    assert preview(["X.txt"], dict(kind="number", start=7))[0]["new"] == "007_X.txt"
    assert preview(["a"], dict(kind="date", date=date(2026, 1, 2)))[0]["new"] == "2026-01-02_a"
    assert preview(["a1"], dict(kind="regex", find=r"\d", replace="b"), ["AB"])[0]["conflict"]
