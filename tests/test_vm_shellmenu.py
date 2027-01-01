from vaultmesh import shellmenu
from vaultmesh.__main__ import main


class Registry:
    HKEY_CURRENT_USER = 1
    REG_SZ = 2

    def __init__(self):
        self.values = {}

    def SetValue(self, root, path, kind, value):
        assert root == 1
        self.values[path] = value

    def DeleteKey(self, root, path):
        del self.values[path]


def test_windows():
    fake = Registry()
    shellmenu.configure(True, platform="win32", registry=fake)
    assert '"%1"' in fake.values[shellmenu.KEY + r"\command"]
    shellmenu.configure(False, platform="win32", registry=fake)
    assert not fake.values


def test_linux(tmp_path, monkeypatch):
    shellmenu.configure(True, platform="linux", base=tmp_path)
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 2
    shellmenu.configure(False, platform="linux", base=tmp_path)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
    file = tmp_path / "a b.txt"
    file.touch()
    calls = []
    monkeypatch.setattr(shellmenu.subprocess, "run", lambda args, check: calls.append(args))
    shellmenu.send([file])
    assert calls[0][-3:] == ["put", str(file), "/a b.txt"]


def test_the_packaged_app_calls_itself(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(shellmenu.sys, "frozen", True, raising=False)
    monkeypatch.setattr(shellmenu.subprocess, "run", lambda args, check: calls.append(args))
    file = tmp_path / "a.txt"
    file.touch()
    assert main(["--send", str(file)]) == 0
    assert calls == [[shellmenu.sys.executable, "put", str(file), "/a.txt"]] and shellmenu._args() == "--send"
