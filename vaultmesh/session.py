"""Whether the screen of this computer is locked right now. None when the system does not say."""

import os
import subprocess
import sys


def screen_locked() -> bool | None:
    try:
        return _ask()
    except Exception:  # noqa: BLE001 - every system has its own way to fail, and none may stop the engine
        return None


def _ask() -> bool | None:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Info(ctypes.Structure):  # WTSINFOEX up to SessionFlags
            _fields_ = [("level", wintypes.DWORD), ("pad", wintypes.DWORD), ("session", wintypes.ULONG),
                        ("state", ctypes.c_int), ("flags", wintypes.LONG)]
        wts = ctypes.WinDLL("wtsapi32")
        wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        buf, n = ctypes.c_void_p(), wintypes.DWORD()
        if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, 25, ctypes.byref(buf), ctypes.byref(n)):
            return None
        try:
            flags = ctypes.cast(buf, ctypes.POINTER(Info)).contents.flags
        finally:
            wts.WTSFreeMemory(buf)
        return {0: True, 1: False}.get(flags)
    if sys.platform == "darwin":
        from Quartz import CGSessionCopyCurrentDictionary
        return bool((CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked", 0))
    if not (session := os.environ.get("XDG_SESSION_ID")):
        return None
    out = subprocess.run(["loginctl", "show-session", session, "-p", "LockedHint", "--value"], capture_output=True, text=True, timeout=3)
    return {"yes": True, "no": False}.get(out.stdout.strip())
