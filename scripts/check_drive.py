"""Mounts a real drive with pretend storage and uses it as Explorer does. Windows only, needs WinFsp.

    uv run python scripts/check_drive.py         a 300 MB file
    uv run python scripts/check_drive.py 2200    a file stored in two parts
    uv run python scripts/check_drive.py 100 4   a connection of 4 MB/s
"""

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

from vaultmesh import cargo
from vaultmesh.config import Config
from vaultmesh.runtime import Runtime

MB = 1 << 20


class _FileOp(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("func", wintypes.UINT), ("src", wintypes.LPCWSTR), ("dst", wintypes.LPCWSTR),
                ("flags", ctypes.c_ushort), ("aborted", wintypes.BOOL), ("names", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]


def explorer(func: int, src, dst=None, recycle: bool = False) -> None:
    """1 move, 2 copy, 3 delete, through the engine behind Explorer's copy window."""
    op = _FileOp(None, func, f"{src}\0", f"{dst}\0" if dst else None, 0x0614 | (0x40 if recycle else 0))
    if (code := ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))) or op.aborted:
        raise OSError(f"Explorer operation {func} on {src} failed with code {code:#x}")


def digest(path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def weight(folder: Path) -> int:
    total = 0
    for base, _, names in os.walk(folder):
        for n in names:
            try:
                total += os.stat(os.path.join(base, n)).st_size
            except OSError:
                pass
    return total


class Watch:
    """The most the cache folder ever held while something ran."""

    def __init__(self, folder: Path):
        self.folder, self.peak, self._stop = folder, 0, threading.Event()

    def __enter__(self):
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        self.began = time.monotonic()
        return self

    def _run(self):
        while not self._stop.wait(0.05):
            self.peak = max(self.peak, weight(self.folder))

    def __exit__(self, *_):
        self.secs = time.monotonic() - self.began
        self._stop.set()
        self._t.join()


def main() -> int:
    mb = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    slow = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    bad = []

    def say(ok, text):
        print("ok    " if ok else "FAILED", text, flush=True)
        if not ok:
            bad.append(text)

    with tempfile.TemporaryDirectory(prefix="vaultmesh-drive-", ignore_cleanup_errors=True, dir=os.environ.get("CHECK_DIR")) as t:
        tmp = Path(t)
        big, folder, back = tmp / "movie.bin", tmp / "folder", tmp / "back"
        noise = os.urandom(MB)
        with open(big, "wb") as f:
            for i in range(mb):
                f.write(i.to_bytes(8, "big") + noise[8:])
        (folder / "sub").mkdir(parents=True)
        back.mkdir()
        for i in range(20):
            (folder / "sub" / f"n{i}.txt").write_text(f"note {i}\n" * 50)
        (folder / "empty.txt").touch()
        Config(tmp / "data").update(label="TEST ONLY")  # nobody should put real files here
        rt = Runtime(tmp / "data", demo=True)
        rt.start()
        try:
            rt.call(rt.engine.drive.mount())
            root = rt.engine.drive.mounted + "\\"
            cache = rt.engine.config.cache_root
            vol = subprocess.run(["powershell", "-NoProfile", "-c",
                                  f"$d=[IO.DriveInfo]'{root}'; \"$($d.VolumeLabel)|$($d.DriveType)|$($d.TotalSize)|$($d.TotalFreeSpace)\""],
                                 capture_output=True, text=True).stdout.strip()
            say(vol.startswith(rt.engine.config["label"] + "|Fixed|"), f"looks like a local disk: {vol}")

            rt.engine.cargo.up.set(slow * MB)
            worst, copying = [0.0], threading.Event()

            def look():
                """What Explorer does to a file that is being copied. It once waited for the whole copy."""
                while not copying.wait(0.2):
                    began = time.monotonic()
                    os.path.exists(root + "movie.bin") and os.stat(root + "movie.bin")
                    worst[0] = max(worst[0], time.monotonic() - began)
            looker = threading.Thread(target=look, daemon=True)
            looker.start()
            with Watch(cache) as w:
                explorer(2, big, root + "movie.bin")
            copying.set()
            looker.join()
            say(worst[0] < 1.5, f"looking at the file during the copy takes at most {worst[0]:.2f} s")
            rt.engine.cargo.up.set(0)
            say(w.peak < 20 * MB, f"copy in, {mb} MB in {w.secs:.0f} s, most disk used by the cache {w.peak / MB:.1f} MB")
            node = rt.engine.manifest.find("/movie.bin")
            say(node and node.size == mb * MB, f"stored in {len(node.parts) if node else 0} part(s) of at most {cargo.PART / MB:.0f} MB")
            say([(e.name, e.stat().st_size) for e in os.scandir(root) if e.is_file()] == [("movie.bin", mb * MB)],
                "the drive shows one file with the full size")

            with Watch(cache) as w:
                explorer(2, root + "movie.bin", back / "movie.bin")
            say(digest(back / "movie.bin") == digest(big), f"copy out is identical, {w.secs:.0f} s, cache peak {w.peak / MB:.1f} MB")

            explorer(2, folder, root + "folder")
            explorer(2, root + "folder", back / "folder")
            same = all((back / "folder" / p.relative_to(folder)).read_bytes() == p.read_bytes() for p in folder.rglob("*") if p.is_file())
            say(same and len(list((back / "folder").rglob("*"))) == 22, "a folder goes in and comes back identical")
            explorer(2, root + "movie.bin", root + "folder\\copy.bin")
            say(os.path.getsize(root + "folder\\copy.bin") == mb * MB, "copy inside the drive")
            explorer(1, root + "folder\\sub\\n1.txt", root + "n1.txt")
            say(os.path.exists(root + "n1.txt") and not os.path.exists(root + "folder\\sub\\n1.txt"), "move inside the drive")
            say(abs(os.path.getmtime(root + "movie.bin") - big.stat().st_mtime) < 2, "the modified date is kept")
            Path(root + "n1.txt").write_text("replaced")
            Path(root + "new.tmp").write_text("saved by renaming")
            os.replace(root + "new.tmp", root + "n2.txt")
            say((Path(root + "n1.txt").read_text(), Path(root + "n2.txt").read_text()) == ("replaced", "saved by renaming"),
                "programs can save whole files")
            for _ in range(30):  # reopening at once must see the change just made
                with open(root + "n1.txt", "r+b") as f:
                    f.seek(3)
                    f.write(b"X")
                with open(root + "n1.txt", "ab") as f:
                    f.write(b"!")
            say(Path(root + "n1.txt").read_text() == "repXaced" + "!" * 30, "edit and append in place, 30 times")
            try:
                with open(root + "movie.bin", "r+b") as f:
                    f.write(b"X")
                say(mb <= 64, "a large file accepted a change in place")
            except OSError:
                say(digest(root + "movie.bin") == digest(big), "a large file refuses changes in place and stays intact")

            many = tmp / "many"
            many.mkdir()
            for i in range(200):
                (many / f"{i}.txt").write_text(str(i) * 100)
            began = time.monotonic()
            explorer(2, many, root + "many")
            say(len(os.listdir(root + "many")) == 200, f"200 small files in {time.monotonic() - began:.0f} s")

            put = rt.engine.carrier.put

            async def broken(*a, **k):
                raise OSError("pretend Telegram is down")
            rt.engine.carrier.put = broken
            (tmp / "precious.bin").write_bytes(b"p" * 80 * MB)
            try:
                explorer(1, tmp / "precious.bin", root + "precious.bin")
                say(False, "a failed move reported success")
            except OSError:
                say((tmp / "precious.bin").stat().st_size == 80 * MB and rt.engine.manifest.find("/precious.bin") is None,
                    "a move of a large file that fails keeps the original")
            (tmp / "small.bin").write_bytes(b"s" * 1000)
            explorer(1, tmp / "small.bin", root + "small.bin")
            Path(root + "quiet.txt").write_text("not lost")
            time.sleep(1)
            say(Path(root + "small.bin").read_bytes() == b"s" * 1000 and Path(root + "quiet.txt").read_text() == "not lost"
                and rt.engine.outbox.waiting() >= 2 and rt.engine.manifest.find("/small.bin") is None,
                "small files stay on the drive and wait while Telegram is down")
            rt.engine.carrier.put = put
            end = time.monotonic() + 40
            while rt.engine.outbox.waiting() and time.monotonic() < end:
                time.sleep(0.2)
            rt.engine.cache.clear()
            say(rt.engine.manifest.find("/small.bin") and Path(root + "small.bin").read_bytes() == b"s" * 1000
                and rt.engine.manifest.find("/quiet.txt"), "and arrive when it is back")
            explorer(3, root + "n2.txt", recycle=True)
            say(not os.path.exists(root + "n2.txt"), "delete with the Recycle Bin on")
            explorer(3, root + "folder")
            say(not os.path.exists(root + "folder"), "delete a folder")
            time.sleep(1)
            say(sorted(os.listdir(root)) == ["many", "movie.bin", "n1.txt", "quiet.txt", "small.bin"], f"on the drive afterwards: {sorted(os.listdir(root))}")
            say(not rt.engine.drive.unsaved() and not rt.engine.drive._direct.files.drafts, "nothing is left waiting")
            say(weight(cache) < 20 * MB, f"cache left on disk: {weight(cache) / MB:.1f} MB")
        except Exception as e:  # noqa: BLE001
            say(False, repr(e))
        finally:
            for line in rt.engine.lines:
                if line["error"] or "rclone" in line["text"]:
                    print("      log:", line["text"][:300])
            os.makedirs(root + "Films\\old")
            rt.call(rt.engine.drive.show(drive := rt.engine.drive.add("/Films", "TEST Films", "")))
            second = rt.engine.drive.extra[drive].target + "\\"
            explorer(2, folder, second + "copied")
            name = subprocess.run(["powershell", "-NoProfile", "-c", f"([IO.DriveInfo]'{second}').VolumeLabel"], capture_output=True, text=True).stdout.strip()
            say(name == "TEST Films" and sorted(os.listdir(second)) == ["copied", "old"] and len(os.listdir(root + "Films\\copied\\sub")) == 20, f"a drive for one folder, {name} at {second[:2]}")
            os.rename(root + "Films", root + "Movies")
            time.sleep(1.2)
            say((Path(second) / "copied" / "sub" / "n3.txt").read_text() == "note 3\n" * 50, "it follows its folder when that gets another name")
            rt.call(rt.engine.drive.drop(drive))
            say(not os.path.exists(second) and rt.engine.manifest.find("/Movies/copied/sub/n3.txt") is not None, "removing it keeps the files")
            rt.call(rt.engine.drive.unmount(force=True))
            rt.stop()
        shutil.rmtree(back, ignore_errors=True)
    print("FAILED" if bad else "ok")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
