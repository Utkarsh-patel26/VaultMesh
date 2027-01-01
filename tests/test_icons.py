"""The marks in File Explorer. With shell/overlay/build.cmd trial, the real extension is asked, loaded into this process and never registered."""

import asyncio
import ctypes
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import stream

from vaultmesh import icons

DLL = Path(__file__).parents[1] / "shell/overlay/build/Trial.dll"
WINDOWS = sys.platform == "win32"


@pytest.fixture
async def marked(boat):
    e = await boat("one")
    e.drive.mounted = "Q:"
    for p in ("/Films/a é.mp4", "/Films/b.mp4", "/plain.txt", "/Work/Sub/x.doc"):
        await e.receive(p, stream(b"data"), 4)
    n = e.manifest.find("/Films/a é.mp4")
    e.offline_files.pin(n, True)
    await e.offline_files.tend()
    e.config.update(syncs=[{"id": "p", "to": "/Work"}])
    e.syncs.conflicts = [{"id": "c", "pair": "p", "path": "Sub/x.doc", "other": "Sub/x (other).doc", "at": 0}]
    t = SimpleNamespace(path="/New/up.bin", kind="up", state="active")
    e.transfers["t"] = t
    e.icons._shown = e.icons._now()
    yield e
    e.transfers.pop("t", None)
    e.drive.mounted = None


WANT = {"Q:\\Films\\a é.mp4": "k", "q:\\films\\A É.MP4": "k", "Q:\\Films\\b.mp4": "-", "Q:\\Films": "-", "Q:\\plain.txt": "-", "Q:\\Work\\Sub\\x.doc": "c",
        "Q:\\Work\\Sub\\x (other).doc": "c", "Q:\\Work": "c", "Q:\\New\\up.bin": "s", "Q:\\New": "s", "Q:\\": "-", "Q:\\not there": "-", "C:\\plain.txt": "-"}


async def test_what_is_drawn(marked):
    assert {p: marked.icons.sign(p).decode() for p in WANT} == WANT
    from vaultmesh.mount import Window
    marked.drive.extra["d"] = SimpleNamespace(target="R:", window=Window(None, "/Films"), files=SimpleNamespace(unsaved=list))
    assert marked.icons.sign("R:\\a é.mp4") == b"k"
    assert marked.icons._outside("/films/b.mp4") == ["Q:\\films\\b.mp4", "R:\\b.mp4"]
    marked.drive.extra.clear()


@pytest.mark.skipif(not DLL.exists(), reason="shell/overlay/build.cmd trial was not run")
async def test_the_real_extension(marked, monkeypatch):
    monkeypatch.setattr(icons, "KEY", r"Software\VaultMesh\Trial")
    monkeypatch.setattr(icons, "PIPE", r"\\.\pipe\VaultMesh.Trial.")
    monkeypatch.setattr(icons, "installed", lambda: True)
    told = []
    monkeypatch.setattr(icons, "_tell", lambda *a: told.append(a))
    ask = Extension()
    assert await asyncio.to_thread(ask, "Q:\\Films\\a é.mp4") == "-", "nobody is there"
    await marked.icons.tend()
    await asyncio.sleep(2.1)  # the letters are looked up again
    try:
        for left in (2, 1, 0):  # after one answer that takes over 40 ms, as on a busy computer, the extension is silent for a while
            got = {p: await asyncio.to_thread(ask, p) for p in WANT}
            if got == WANT or not left:
                break
            await asyncio.sleep(5.5)
        assert got == WANT
        began = time.perf_counter()
        await asyncio.to_thread(lambda: [ask(f"Q:\\Films\\{i}.mp4") for i in range(200)])
        each = (time.perf_counter() - began) / 200
        assert each < 0.02, each

        # The app hangs: Explorer gives up at once and then leaves it alone for a while.
        def hang():
            began = time.perf_counter()
            got = [ask(f"Q:\\Films\\hang {i}") for i in range(500)]
            return set(got), time.perf_counter() - began
        work = asyncio.get_running_loop().run_in_executor(None, hang)
        await asyncio.sleep(0)
        time.sleep(0.6)  # noqa: ASYNC251 - the point of it
        got, took = await work
        assert got == {"-"} and took < 0.3, took
        marked.transfers.pop("t")
        await marked.icons.tend()
        assert "q:\\new\\up.bin" in {x.lower() for a in told for x in a[0]}
    finally:
        await marked.icons.stop()
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, icons.KEY)
    assert await asyncio.to_thread(ask, "Q:\\Films\\never asked") == "-"


class Extension:
    """Talks to the DLL the way Explorer does: class object, instance, IsMemberOf."""

    def __init__(self, dll=DLL):
        import uuid
        self.dll = ctypes.WinDLL(str(dll))

        def guid(text):
            return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)

        def method(obj, i, *types):
            table = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[i])
            return lambda *a: fn(obj, *a)
        self.kinds = []
        P = ctypes.c_void_p
        for last, sign in (("1", "c"), ("2", "s"), ("3", "k")):
            factory, it = P(), P()
            assert self.dll.DllGetClassObject(guid(f"6f1f0c51-3a0e-4c55-9b7e-2d418a5c100{last}"), guid("00000001-0000-0000-c000-000000000046"), ctypes.byref(factory)) == 0
            assert method(factory, 3, P, P, P)(None, guid("0c6c4200-c589-11d0-999a-00c04fd655e1"), ctypes.byref(it)) == 0
            method(factory, 2)()
            file, index, flags = ctypes.create_unicode_buffer(260), ctypes.c_int(), ctypes.c_ulong()
            assert method(it, 4, P, ctypes.c_int, P, P)(file, 260, ctypes.byref(index), ctypes.byref(flags)) == 0
            assert Path(file.value).name == Path(dll).name and flags.value == 3
            assert ctypes.windll.shell32.ExtractIconExW(file.value, index.value, None, None, 0) in (1, 3)
            self.kinds.append((method(it, 3, ctypes.c_wchar_p, ctypes.c_ulong), sign))

    def __call__(self, path: str) -> str:
        got = [sign for ask, sign in self.kinds if ask(path, 0) == 0]
        assert len(got) < 2
        return got[0] if got else "-"
