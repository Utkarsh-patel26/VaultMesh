"""Emptying the clipboard after a secret was copied, but never something else that was copied since."""

import subprocess
import sys


def _tool(args: list[str], text: str | None = None) -> str:
    try:
        return subprocess.run(args, input=text, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _windows(value: str) -> bool:
    import ctypes
    import time
    from ctypes import wintypes
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    u.OpenClipboard.argtypes, u.GetClipboardData.argtypes, u.GetClipboardData.restype = [wintypes.HWND], [wintypes.UINT], wintypes.HANDLE
    k.GlobalLock.argtypes, k.GlobalLock.restype, k.GlobalUnlock.argtypes = [wintypes.HGLOBAL], ctypes.c_void_p, [wintypes.HGLOBAL]
    for _ in range(10):  # another program may be using it this moment
        if u.OpenClipboard(None):
            break
        time.sleep(0.1)
    else:
        return False
    try:
        handle = u.GetClipboardData(13)  # CF_UNICODETEXT
        spot = handle and k.GlobalLock(handle)
        if not spot:
            return False
        now = ctypes.wstring_at(spot)
        k.GlobalUnlock(handle)
        return now == value and bool(u.EmptyClipboard())
    finally:
        u.CloseClipboard()


def clear(value: str) -> bool:
    """True when `value` was still there and is gone now."""
    if not value:
        return False
    if sys.platform == "win32":
        return _windows(value)
    if sys.platform == "darwin":
        return _tool(["pbpaste"]) == value and (_tool(["pbcopy"], "") or True)
    for read, write in ((["wl-paste", "-n"], ["wl-copy", "--clear"]), (["xclip", "-o", "-sel", "c"], ["xclip", "-i", "-sel", "c"])):
        if _tool(read) == value:
            _tool(write, "")
            return True
    return False
