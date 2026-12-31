"""Registers the Explorer extension for real, lets Windows draw with it and removes it. For throwaway computers with administrator rights:
uv run python scripts/check_icons.py yes-change-this-computer"""

# ruff: noqa: ASYNC221 - nothing else runs meanwhile
import asyncio
import ctypes
import subprocess
import sys
import tempfile
import winreg
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vaultmesh import icons  # noqa: E402

SLOTS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\ShellIconOverlayIdentifiers"
LOOK = """
import ctypes, sys
from ctypes import wintypes
class Info(ctypes.Structure):
    _fields_ = [("icon", wintypes.HANDLE), ("index", ctypes.c_int), ("attr", wintypes.DWORD), ("name", wintypes.WCHAR * 260), ("kind", wintypes.WCHAR * 80)]
ctypes.windll.ole32.CoInitializeEx(None, 2)
s = ctypes.windll.shell32
s.SHGetFileInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.UINT, wintypes.UINT]
s.SHGetFileInfoW.restype = ctypes.c_size_t
for p in sys.argv[1:]:
    i = Info()
    assert s.SHGetFileInfoW(p, 0, ctypes.byref(i), ctypes.sizeof(i), 0x100 | 0x40)
    print(i.index >> 24 & 255)
"""


def slots():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, SLOTS) as k:
        return [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]


async def main():
    dll, before = icons.library(), slots()
    tool = ["regsvr32", "/s"]
    assert dll and not icons.installed()
    subprocess.run([*tool, str(dll)], check=True, timeout=60)
    assert icons.installed() and [s for s in slots() if "VaultMesh" in s] == [" VaultMesh1", " VaultMesh2", " VaultMesh3"]
    assert icons.library().read_bytes() == Path(winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, icons.CLASS)).read_bytes()
    print("ok     registered, from Program Files")
    with tempfile.TemporaryDirectory() as tmp:
        files = [Path(tmp).resolve() / f"{n}.txt" for n in ("conflict", "sent", "kept", "plain")]
        for f in files:
            f.write_text("x")
        signs = dict(zip((f.name for f in files), (b"c", b"s", b"k", b"-"), strict=True))
        fake = SimpleNamespace(sign=lambda p: signs.get(Path(p).name, b"-"))
        session = wintypes.DWORD()
        ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(session))
        pipe, = await asyncio.get_running_loop().start_serving_pipe(lambda: icons._Answer(fake), f"{icons.PIPE}{session.value}")
        icons._write_letters(1 << ord(str(files[0])[0].upper()) - 65)
        p = await asyncio.create_subprocess_exec(sys.executable, "-c", LOOK, *map(str, files), stdout=subprocess.PIPE)
        got = [int(x) for x in (await asyncio.wait_for(p.communicate(), 60))[0].split()]
        pipe.close()
        icons._write_letters(0)
    assert len(got) == 4 and got[3] == 0 and all(got[:3]) and len(set(got)) == 4, got
    print("ok     Windows draws three different marks, and none on a plain file:", got)
    subprocess.run([*tool, "/u", str(dll)], check=True, timeout=60)
    assert not icons.installed() and slots() == before
    for hive in (r"SOFTWARE\Classes\CLSID", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Shell Extensions\Approved"):
        out = subprocess.run(["reg", "query", rf"HKLM\{hive}", "/f", "6F1F0C51-3A0E-4C55", "/s"], capture_output=True, text=True).stdout
        assert "6F1F0C51" not in out.upper().replace("/F", ""), out
    print("ok     removed without a trace, files:", [str(p) for p in Path(r"C:\Program Files").glob("VaultMesh*")])


if sys.argv[1:] != ["yes-change-this-computer"]:
    sys.exit(__doc__)
asyncio.run(main())
