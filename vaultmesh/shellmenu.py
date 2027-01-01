"""Per-user shell actions for an installed copy of the package."""

import os
import shlex
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

TITLE = "Send to VaultMesh"
KEY = r"Software\Classes\*\shell\VaultMesh.Send"


def _args():
    return "--send" if getattr(sys, "frozen", False) else "-I -m vaultmesh.shellmenu"


def _registry(remove, registry):
    if registry is None:
        import winreg as registry
    root = registry.HKEY_CURRENT_USER
    if remove:
        for path in (KEY + r"\command", KEY):
            with suppress(FileNotFoundError):
                registry.DeleteKey(root, path)
    else:
        command = f'"{sys.executable}" {_args()} "%1"'
        registry.SetValue(root, KEY, registry.REG_SZ, TITLE)
        registry.SetValue(root, KEY + r"\command", registry.REG_SZ, command)


def _entries(base):
    args = _args()
    yield base / "nautilus/scripts" / TITLE, f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {args} "$@"\n'
    program = sys.executable.replace("%", "%%").replace('"', '\\\\"')
    yield base / "kio/servicemenus/vaultmesh-send.desktop", f"""[Desktop Entry]
Type=Service
MimeType=application/octet-stream;
Actions=VaultMeshSend;

[Desktop Action VaultMeshSend]
Name={TITLE}
Exec="{program}" {args} %F
"""


def configure(enabled, *, platform=None, base=None, registry=None):
    platform = platform or sys.platform
    if platform == "win32":
        _registry(not enabled, registry)
    elif platform == "linux":
        base = base or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        for path, body in _entries(base):
            if path.is_symlink():
                raise FileExistsError(path)
            if path.exists() and path.read_text("utf8") != body:
                raise FileExistsError(path)
            if enabled:
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists():
                    with path.open("x", encoding="utf8", newline="\n") as file:
                        file.write(body)
                path.chmod(0o700)
            else:
                path.unlink(missing_ok=True)
    else:
        raise ValueError("Unsupported file manager")


def send(paths):
    for name in paths:
        source = Path(name).absolute()
        if not source.is_file():
            raise ValueError("Select files only")
        module = [] if getattr(sys, "frozen", False) else ["-I", "-m", "vaultmesh"]
        subprocess.run([sys.executable, *module, "put", str(source), "/" + source.name],
                       check=True)


if __name__ == "__main__":
    send(sys.argv[1:])
