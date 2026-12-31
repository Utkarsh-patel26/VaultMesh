"""Read-only discovery. Never use a mount path as a persistent identity."""

import json
import plistlib
import subprocess
import sys
from pathlib import Path


def saves(home=None, platform=None):
    home = Path.home() if home is None else Path(home)
    platform = platform or sys.platform
    candidates = ["Saved Games", "Documents/My Games", ".minecraft/saves"]
    candidates += {
        "win32": ["AppData/Roaming/.minecraft/saves", "AppData/Roaming/StardewValley/Saves",
                  "AppData/LocalLow", "AppData/Local/Steam/userdata"],
        "darwin": ["Library/Application Support/minecraft/saves", "Library/Application Support/Steam/userdata"],
        "linux": [".local/share/Steam/userdata", ".config/StardewValley/Saves", ".local/share/lutris"],
    }.get(platform, [])
    return [home / name for name in candidates if (home / name).is_dir()]


def _run(*args):
    return subprocess.check_output(args, timeout=5, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _linux(devices, removable=False):
    for device in devices:
        external = removable or device.get("rm") or device.get("tran") == "usb"
        if external:
            yield device.get("uuid"), device.get("mountpoint")
        yield from _linux(device.get("children", []), external)


def _letters():
    """Asks Windows directly: starting PowerShell every few seconds would cost far more. Only drives Windows calls removable are
    touched, never network drives, one of which may be ours."""
    import ctypes
    k = ctypes.windll.kernel32
    mask = k.GetLogicalDrives()
    for i in range(26):
        root = f"{chr(65 + i)}:\\"
        if mask >> i & 1 and k.GetDriveTypeW(root) == 2:
            serial = ctypes.c_uint32()
            if k.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, None, 0) and serial.value:
                yield f"{serial.value:08X}", root


def _volumes(platform):
    if platform == "linux":
        yield from _linux(json.loads(_run("lsblk", "-J", "-o", "RM,TRAN,UUID,MOUNTPOINT,NAME"))["blockdevices"])
    elif platform == "win32":
        yield from _letters()
    elif platform == "darwin":
        for mount in Path("/Volumes").iterdir():
            info = plistlib.loads(_run("diskutil", "info", "-plist", str(mount)))
            if info.get("RemovableMedia") or info.get("BusProtocol") == "USB":
                yield info.get("VolumeUUID"), info.get("MountPoint")


def removable(platform=None):
    found = []
    try:
        for uid, path in _volumes(platform or sys.platform):
            if uid and path:
                found.append({"id": str(uid).casefold(), "path": path})
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return found
