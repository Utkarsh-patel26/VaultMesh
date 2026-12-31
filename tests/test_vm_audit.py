import pytest

from vaultmesh.audit import Audit, last, verify


def test_rotation(tmp_path):
    log = Audit(tmp_path, 128)
    log.append("read", "ok", 1)
    tip = Audit(tmp_path, 128).append("write", "ok", 2)
    assert verify(tmp_path, tip) == tip
    assert last(tmp_path, 1)[0]["number"] == 2
    first, second = sorted(tmp_path.iterdir())
    first.write_bytes(first.read_bytes().replace(b"read", b"copy"))
    with pytest.raises(ValueError):
        verify(tmp_path)


def test_tip(tmp_path):
    tip = Audit(tmp_path).append("read", "ok", 1)
    file = next(tmp_path.iterdir())
    file.write_bytes(file.read_bytes().replace(b"read", b"copy"))
    with pytest.raises(ValueError):
        verify(tmp_path, tip)
