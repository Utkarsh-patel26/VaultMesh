"""Starting at sign-in, and the icons. The Windows registry and the real desktop are not touched by tests."""

import asyncio
import plistlib
import shlex
import sys

import pytest

from vaultmesh import autostart, engine


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(autostart, "command", lambda: ["/home/a b/100%/py'thon", "-m", "vaultmesh", "--hidden"])
    return tmp_path


def test_linux(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert not autostart.is_on()
    autostart.turn(True)
    text = (home / ".config/autostart/vaultmesh.desktop").read_text()
    line = next(x for x in text.splitlines() if x.startswith("Exec="))[5:]
    assert shlex.split(line.replace("%%", "%").replace("\\\\", "\\")) == autostart.command()
    assert autostart.is_on()
    autostart.turn(False)
    autostart.turn(False)
    assert not autostart.is_on()


def test_mac(home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    autostart.turn(True)
    entry = plistlib.loads((home / "Library/LaunchAgents/app.vaultmesh.plist").read_bytes())
    assert entry["ProgramArguments"] == autostart.command() and entry["RunAtLoad"] and autostart.is_on()
    autostart.turn(False)
    assert not autostart.is_on()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")
def test_shortcuts(tmp_path, monkeypatch):
    exe = tmp_path / "it's a ह folder" / "pythonw.exe"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setattr(autostart, "command", lambda: [str(exe), "-m", "vaultmesh", "--hidden"])
    autostart.add_shortcuts([tmp_path])
    autostart.add_shortcuts([tmp_path])  # again does no harm
    raw = (tmp_path / "VaultMesh.lnk").read_bytes()
    assert "-m vaultmesh".encode("utf-16-le") in raw and "--hidden".encode("utf-16-le") not in raw
    assert exe.name.encode("utf-16-le") in raw and "icon.ico".encode("utf-16-le") in raw and autostart.ICON.is_file()


@pytest.fixture
def quiet(monkeypatch, tmp_path):
    """What the app would change on this computer, written down instead."""
    did = []
    monkeypatch.setattr(autostart, "turn", lambda on: did.append(on))
    monkeypatch.setattr(autostart, "add_shortcuts", lambda: did.append("icons"))
    monkeypatch.delenv("VAULTMESH_HOME", raising=False)
    monkeypatch.setattr(engine, "usual_home", lambda: tmp_path / "one")
    return did


async def aboard_again(e):
    e.demo = False
    e.config.update(provider={"kind": "pretend"})  # no channel to look for
    await e._aboard()
    e._chores.cancel()
    await asyncio.sleep(0.2)


async def test_the_first_sign_in_sets_it_up_once(boat, quiet):
    e = await boat()
    e.windowed = True
    await aboard_again(e)
    assert quiet == ([True, "icons"] if sys.platform == "win32" else [True])
    await aboard_again(e)  # switched off meanwhile: that lasts
    assert quiet.count(True) == 1


@pytest.mark.parametrize("why", ["server", "other folder", "portable"])
async def test_it_leaves_other_computers_alone(boat, quiet, monkeypatch, tmp_path, why):
    e = await boat()
    e.windowed = why != "server"
    if why == "other folder":
        monkeypatch.setattr(engine, "usual_home", lambda: tmp_path / "usual")
    if why == "portable":
        monkeypatch.setenv("VAULTMESH_HOME", str(tmp_path / "one"))
    await aboard_again(e)
    assert quiet == [] and not e.config["settled_in"]
