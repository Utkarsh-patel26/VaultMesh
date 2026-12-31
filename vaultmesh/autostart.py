"""Starting VaultMesh when the user signs in: the registry, a desktop entry or a launch agent."""

import os
import plistlib
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AGENT = "app.vaultmesh"


def command() -> list[str]:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return [str(exe), "--hidden"]
    quiet = exe.with_name("pythonw.exe")
    return [str(quiet if quiet.exists() else exe), "-m", "vaultmesh", "--hidden"]


def _file() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/LaunchAgents" / f"{AGENT}.plist"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart/vaultmesh.desktop"


def _quoted(word: str) -> str:
    """The quoting rules of desktop entries: escaped once for the argument, once for the file."""
    for c in '\\"`$':
        word = word.replace(c, "\\" + c)
    return '"' + word.replace("\\", "\\\\").replace("%", "%%") + '"'


def is_on() -> bool:
    if sys.platform != "win32":
        return _file().exists()
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "VaultMesh")
            return True
    except OSError:
        return False


def turn(on: bool) -> None:
    if sys.platform != "win32":
        f = _file()
        if not on:
            f.unlink(missing_ok=True)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            f.write_bytes(plistlib.dumps({"Label": AGENT, "ProgramArguments": command(), "RunAtLoad": True}))
        else:
            f.write_text("[Desktop Entry]\nType=Application\nName=VaultMesh\n"
                         f"Exec={' '.join(map(_quoted, command()))}\nTerminal=false\n", "utf-8")
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            exe, *rest = command()
            winreg.SetValueEx(k, "VaultMesh", 0, winreg.REG_SZ, " ".join([f'"{exe}"', *rest]))
        else:
            try:
                winreg.DeleteValue(k, "VaultMesh")
            except FileNotFoundError:
                pass
