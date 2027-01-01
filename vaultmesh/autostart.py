"""Starting VaultMesh when the user signs in: the registry, a desktop entry or a launch agent. And the icons to open it with."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AGENT = "app.vaultmesh"
ICON = Path(__file__).parent / "web" / "icon.ico"
# Windows knows where the desktop really is, for example in OneDrive. The values come from the environment, so no quoting is needed.
# WScript.Shell only makes the empty file: it refuses paths with letters outside the system's own alphabet.
LINKS = """$ErrorActionPreference = 'Stop'
$script = New-Object -ComObject WScript.Shell
$shell = New-Object -ComObject Shell.Application
$folders = if ($env:VM_FOLDERS) { $env:VM_FOLDERS.Split('|') } else { [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs') }
foreach ($folder in $folders) {
  $script.CreateShortcut((Join-Path $folder 'VaultMesh.lnk')).Save()
  $link = $shell.NameSpace($folder).ParseName('VaultMesh.lnk').GetLink
  $link.Path = $env:VM_TARGET
  $link.Arguments = $env:VM_ARGS
  $link.WorkingDirectory = $env:VM_START
  $link.SetIconLocation($env:VM_ICON, 0)
  $link.Description = 'Opens the VaultMesh window'
  $link.Save()
}"""


def command() -> list[str]:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        quiet = exe.with_name("VaultMesh.exe")  # the same program without a console
        return [str(quiet if quiet.exists() else exe), "--hidden"]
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


def add_shortcuts(folders: list[Path] | None = None) -> None:
    """Windows: an icon on the desktop and in the Start menu. It opens the window, also of a VaultMesh that already runs."""
    exe, *rest = command()
    rest.remove("--hidden")
    env = os.environ | {"VM_TARGET": exe, "VM_ARGS": " ".join(rest), "VM_START": str(Path(exe).parent), "VM_ICON": str(ICON),
                        "VM_FOLDERS": "|".join(map(str, folders or []))}
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", LINKS], env=env, timeout=60,
                          capture_output=True, text=True, errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode:
        raise OSError(done.stderr.strip()[:300] or "Windows did not make the shortcuts.")
