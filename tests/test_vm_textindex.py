import apsw

from vaultmesh.textindex import TextIndex


def test_index():
    index = TextIndex(apsw.Connection(":memory:"))
    index.add("a", "Café red green")
    assert index.search("cafe green")[0]["id"] == "a"
    index.replace("a", "blue")
    assert index.search("red") == []
    assert index.search("blue") == [dict(id="a", excerpt="blue")]
    index.remove("a")
    assert not index.search("blue")


def test_untrusted():
    index = TextIndex(apsw.Connection(":memory:"))
    index.add("1", "word")
    for q in ['" OR "a', "*^():", "NEAR(", "x' DROP TABLE vm_text", "\x00\ud800", "a " * 50000]:
        assert index.search(q) == []
    assert index.search("word")
