"""Secrets at rest. On Windows they are bound to the Windows account (DPAPI); elsewhere they rely on
the 0600 permissions of the config file."""

import base64
import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _NO_PROMPT = 1

    def _dpapi(fn, raw: bytes) -> bytes:
        buf = ctypes.create_string_buffer(raw, len(raw))
        src = _Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = _Blob()
        if not fn(ctypes.byref(src), None, None, None, None, _NO_PROMPT, ctypes.byref(dst)):
            raise OSError(ctypes.get_last_error(), "Windows could not process the saved secret")
        try:
            return ctypes.string_at(dst.data, dst.size)
        finally:
            _kernel32.LocalFree(dst.data)

    def protect(text: str) -> str:
        return "dpapi:" + base64.b64encode(_dpapi(_crypt32.CryptProtectData, text.encode())).decode()
else:
    def protect(text: str) -> str:
        return "plain:" + base64.b64encode(text.encode()).decode()


def reveal(stored: str) -> str:
    kind, _, body = stored.partition(":")
    raw = base64.b64decode(body)
    if kind == "dpapi":
        if sys.platform != "win32":
            raise OSError("This secret was saved on Windows and only opens there")
        raw = _dpapi(_crypt32.CryptUnprotectData, raw)
    return raw.decode()
