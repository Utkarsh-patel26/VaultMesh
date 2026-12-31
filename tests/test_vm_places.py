import json

from vaultmesh import places


def test_saves(tmp_path):
    path = tmp_path / "Saved Games"
    path.mkdir()
    assert places.saves(tmp_path, "win32") == [path]


def test_usb(monkeypatch):
    child = dict(uuid="ABC", mountpoint="/stick")
    devices = [dict(rm=True, children=[child]), dict(rm=False, uuid="internal", mountpoint="/")]
    monkeypatch.setattr(places, "_run", lambda *a: json.dumps(dict(blockdevices=devices)))
    assert places.removable("linux") == [dict(id="abc", path="/stick")]
    monkeypatch.setattr(places, "_letters", lambda: [("ABC", "F:\\")])
    assert places.removable("win32") == [dict(id="abc", path="F:\\")]
