"""Starting at sign-in on Linux and macOS. The Windows registry is not touched by tests."""

import plistlib
import shlex
import sys

import pytest

from vaultmesh import autostart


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
