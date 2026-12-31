import io
import itertools
import random

import pytest

from vaultmesh.erasure import rebuild, split


@pytest.mark.parametrize("k,m", [(1, 1), (2, 3), (4, 2), (16, 8), (30, 10)])
def test_loss(k, m):
    rng = random.Random(128)
    data = rng.randbytes(1357)
    files = [io.BytesIO() for _ in range(k + m)]
    info = split(io.BytesIO(data), files, k, m, 31)
    ids = range(k + m)
    patterns = (itertools.chain.from_iterable(itertools.combinations(ids, n) for n in range(m + 1))
                if k < 10 else (rng.sample(ids, rng.randrange(m + 1)) for _ in range(20)))
    for missing in patterns:
        out = io.BytesIO()
        remaining = {i: files[i] for i in ids if i not in missing}
        assert rebuild(remaining, out, info) == sorted(missing)
        assert out.getvalue() == data


def test_bad():
    files = [io.BytesIO() for _ in range(3)]
    info = split(io.BytesIO(b"abc"), files, 2, 1)
    files[0].write(b"x")
    out = io.BytesIO()
    assert rebuild(dict(enumerate(files)), out, info) == [0]
    assert out.getvalue() == b"abc"
    with pytest.raises(ValueError):
        rebuild({0: files[0], 1: files[1]}, io.BytesIO(), info)
