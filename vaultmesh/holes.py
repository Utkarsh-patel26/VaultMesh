"""Files with long runs of zeros, such as disk images: the runs are left out when writing, so they take no space on this computer."""

import os
import sys

GRAIN = 64 << 10  # NTFS keeps holes in units of this size

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]

    def _allow(f) -> None:
        got = wintypes.DWORD()
        _k32.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x900C4, None, 0, None, 0, ctypes.byref(got), None)  # FSCTL_SET_SPARSE
else:
    def _allow(f) -> None:
        """Any gap is a hole here."""


class Writer:
    """Writes to the end of an open file, opened without append mode. Call `close` last: it sets the length."""

    def __init__(self, f):
        self.f, self._sparse = f, False

    def write(self, data: bytes) -> None:
        at, view = self.f.tell(), memoryview(data)
        begin = 0  # what is waiting to be written
        i = -at % GRAIN
        while i + GRAIN <= len(data):
            if data.count(0, i, i + GRAIN) == GRAIN:
                end = i
                while end + GRAIN <= len(data) and data.count(0, end, end + GRAIN) == GRAIN:
                    end += GRAIN
                if not self._sparse:
                    _allow(self.f)  # a file system without holes ignores it and stores zeros
                    self._sparse = True
                self.f.write(view[begin:i])
                self.f.seek(end - i, os.SEEK_CUR)
                begin = i = end
            else:
                i += GRAIN
        self.f.write(view[begin:])

    def close(self) -> None:
        self.f.truncate(self.f.tell())
