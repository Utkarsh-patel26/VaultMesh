from vaultmesh.foresight import predict


def test_order():
    seq = [(i, "f", i) for i in range(4)]
    guesses = predict(seq, range(10), 3)
    assert [g["id"] for g in guesses] == [4, 5, 6]
    assert guesses[0]["confidence"] > predict(seq[-1:], range(10))[0]["confidence"]
    assert predict([(4, 0, 0), (3, 0, 1)], range(8))[0]["id"] == 2


def test_pairs():
    history = [(v, "f", n) for n, v in enumerate("abababa")]
    assert predict(history)[0] == dict(id="b", confidence=0.75, reason="history")
    assert not predict([("a", "f", 0), ("b", "f", 99999), ("a", "f", 100000)])
    assert not predict([])
