import pytest

from vaultmesh.party import Party


def test_delay_and_loss():
    t = 0
    a = Party("a", "a", lambda: t + 20)
    b = Party("b", "a", lambda: t)
    ping = b.probe()
    t += 0.2
    reply = a.reply(ping)
    t += 0.2
    b.measure("a", reply)
    old = a.command("play", 5)
    t += 0.4
    assert b.receive("a", old)
    assert b.target() == pytest.approx(5.4)
    assert b.correction(5)["rate"] > 1
    a.command("seek", 50)
    t += 2
    assert b.receive("a", a.command())
    assert b.correction(7)["seek"] == pytest.approx(52)
    assert not b.receive("a", old)
    paused = a.command("pause")
    t += 3
    b.receive("a", paused)
    assert b.target() == pytest.approx(52)


def test_authority():
    p = Party("b", "a", lambda: 0)
    with pytest.raises(PermissionError):
        p.command("play")
    assert not p.receive("c", {})
    p.appoint("b", 1)
    assert p.command("play")["playing"]
    assert not p.receive("a", {"epoch": 0})
