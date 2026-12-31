from vaultmesh import power


def test_linux(tmp_path, monkeypatch):
    folder = tmp_path / "BAT0"
    folder.mkdir()
    for name, value in {"type": "Battery", "capacity": "54", "status": "Discharging"}.items():
        (folder / name).write_text(value)
    monkeypatch.setattr(power, "_run", lambda *args: "u 1")
    assert power.status("linux", tmp_path) == dict(on_battery=True, level=54, metered=True)


def test_platforms(monkeypatch):
    monkeypatch.setattr(power, "_run", lambda cmd, *args: {"pmset": "AC Power 90%", "swift": "false",
                                                          "powershell.exe": "Fixed"}[cmd])
    assert power.status("darwin") == dict(on_battery=False, level=90, metered=False)
    monkeypatch.setattr(power, "_battery", lambda *args: (None, 255))
    assert power.status("win32") == dict(on_battery=None, level=None, metered=True)
    monkeypatch.setattr(power, "_run", None)
    assert set(power.status("linux").values()) == {None}
