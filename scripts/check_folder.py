"""Mounts a real drive with pretend storage on Linux or macOS and uses it with ordinary programs. Needs FUSE.

    uv run python scripts/check_folder.py        a 300 MB file
    uv run python scripts/check_folder.py 2200   a file stored in two parts
"""

import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from vaultmesh.config import Config
from vaultmesh.runtime import Runtime

MB = 1 << 20
bad = []


def say(ok, text):
    print("ok    " if ok else "FAILED", text, flush=True)
    if not ok:
        bad.append(text)


def sh(command: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=120, env={**os.environ, **env})


def digest(path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def weight(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def use(rt, tmp: Path, root: Path, mb: int) -> None:
    find = rt.engine.manifest.find
    env = {"T": str(tmp), "R": str(root)}
    big, noise = tmp / "movie.bin", os.urandom(MB)
    with open(big, "wb") as f:
        for i in range(mb):
            f.write(i.to_bytes(8, "big") + noise[8:])
    os.utime(big, (1.6e9, 1.6e9))
    (tmp / "folder/sub").mkdir(parents=True)
    for i in range(50):
        (tmp / f"folder/sub/n{i}.txt").write_text(f"note {i}\n" * 50)
    (tmp / "folder/empty.txt").touch()

    began = time.monotonic()
    p = sh('cp -p "$T/movie.bin" "$R/"', **env)
    node = find("/movie.bin")
    say(p.returncode == 0 and node and node.size == mb * MB, f"cp in, {mb} MB in {time.monotonic() - began:.0f} s, "
        f"{len(node.parts) if node else 0} part(s), stored before cp ends {p.stderr}")
    say(node and abs(node.mtime - 1.6e9) < 1, "the modified date is kept")
    p = sh('cp "$R/movie.bin" "$T/back.bin" & cat "$R/movie.bin" | cmp - "$T/movie.bin"; a=$?; wait $!; exit $a', **env)
    say(p.returncode == 0 and digest(tmp / "back.bin") == digest(big), f"two programs read it at once, identical {p.stderr}")
    p = sh('cp -r "$T/folder" "$R/" && diff -r "$T/folder" "$R/folder" && ls "$R/folder/sub" | wc -l', **env)
    say(p.returncode == 0 and p.stdout.strip() == "50", f"a folder goes in and reads back identical {p.stdout}{p.stderr}")
    p = sh('cd "$R" && tar cf - folder | tar xf - -C "$T/../out" && diff -r folder "$T/../out/folder"', **env)
    say(p.returncode == 0, f"tar from the drive {p.stderr}")
    p = sh('cd "$R" && { echo one; echo two; } > a.txt && echo three >> a.txt && sed "s/two/2/" a.txt > b.txt && mv b.txt a.txt && cat a.txt', **env)
    say(p.stdout == "one\n2\nthree\n", f"shell redirects, append, replace by renaming: {p.stdout!r} {p.stderr}")
    p = sh('cd "$R" && { head -c 70000000 "$T/movie.bin"; } > c.bin && head -c 70000000 "$T/movie.bin" | cmp - c.bin', **env)
    say(p.returncode == 0, f"a shell redirect of 70 MB {p.stderr}")
    p = sh('cd "$R" && mv folder/sub/n1.txt n1.txt && test ! -e folder/sub/n1.txt && test -s n1.txt && mv folder F2 && ls F2/sub | wc -l', **env)
    say(p.stdout.strip() == "49", f"move and rename {p.stderr}")
    for _ in range(30):
        with open(root / "a.txt", "r+b") as f:
            f.seek(1)
            f.write(b"X")
        with open(root / "a.txt", "ab") as f:
            f.write(b"!")
    say((root / "a.txt").read_text() == "oXe\n2\nthree\n" + "!" * 30, "edit and append in place, 30 times")

    with open(root / "n1.txt") as f:
        os.unlink(root / "n1.txt")
        say(not (root / "n1.txt").exists() and f.read().startswith("note 1\n"), "a deleted file stays readable while it is open")
    time.sleep(0.5)
    names = [n.name for n in rt.engine.manifest.trash()] if hasattr(rt.engine.manifest, "trash") else []
    left = [n.name for n in rt.engine.manifest.children(rt.engine.manifest.need("/").id)]
    say(not any(".fuse_hidden" in n for n in names + left), f"it went to the trash under its own name, left: {left}")

    put = rt.engine.carrier.put

    async def broken(*a, **k):
        raise OSError("pretend Telegram is down")
    rt.engine.carrier.put = broken
    (tmp / "precious.bin").write_bytes(b"p" * 80 * MB)
    p = sh('mv "$T/precious.bin" "$R/"', **env)
    say(p.returncode != 0 and (tmp / "precious.bin").exists() and (tmp / "precious.bin").stat().st_size == 80 * MB,
        f"mv of a large file that fails says so and keeps the original: {p.stderr.strip()[-90:]}")
    (tmp / "small.bin").write_bytes(b"s" * 1000)
    p = sh('mv "$T/small.bin" "$R/"', **env)
    say(p.returncode == 0 and (root / "small.bin").read_bytes() == b"s" * 1000 and rt.engine.outbox.waiting()
        and rt.engine.manifest.find("/small.bin") is None, "a small file stays on the drive and waits while Telegram is down")
    rt.engine.carrier.put = put
    end = time.monotonic() + 40
    while rt.engine.outbox.waiting() and time.monotonic() < end:
        time.sleep(0.2)
    rt.engine.cache.clear()
    say(rt.engine.manifest.find("/small.bin") and (root / "small.bin").read_bytes() == b"s" * 1000, "and arrives when it is back")
    say(weight(rt.engine.config.cache_root) < 20 * MB, f"cache on disk {weight(rt.engine.config.cache_root) / MB:.1f} MB")
    st = os.stat(root)
    say(st.st_uid == os.getuid() and os.statvfs(root).f_bavail > 0, "the drive belongs to the user and has room")

    rt.engine.cargo.down.set(4 * MB)
    slowest, stop = [0.0], threading.Event()

    def look():
        while not stop.wait(0.1):
            began = time.monotonic()
            os.stat(root / "movie.bin")
            with open(root / "movie.bin", "rb"):
                pass
            os.listdir(root)
            slowest[0] = max(slowest[0], time.monotonic() - began)
    t = threading.Thread(target=look)
    t.start()
    sh('head -c 24000000 "$R/movie.bin" > /dev/null', **env)
    stop.set()
    t.join()
    rt.engine.cargo.down.set(0)
    say(slowest[0] < 1.5, f"looking at a file while it is copied out slowly takes at most {slowest[0]:.2f} s")


def crash(tmp: Path) -> None:
    """The app is killed, or told to stop. Neither may leave a folder nobody can open."""
    data, where = tmp / "data2", tmp / "mnt2"
    Config(data).update(label="TEST ONLY", mount_dir=str(where))
    child = ("import sys,faulthandler;faulthandler.dump_traceback_later(15);from pathlib import Path;from vaultmesh.runtime import Runtime;from vaultmesh.__main__ import leave_when_told;"
             "import threading;done=threading.Event();rt=Runtime(Path(sys.argv[1]),True);leave_when_told(rt);rt.start();"
             "rt.server.on_quit=done.set;rt.call(rt.engine.drive.mount());print('up',flush=True);done.wait();rt.stop()")
    for sig, title in ((signal.SIGKILL, "a killed app does not block the next start"), (signal.SIGTERM, "being told to stop unmounts")):
        p = subprocess.Popen([sys.executable, "-c", child, str(data)], stdout=subprocess.PIPE, text=True)
        up = p.stdout.readline().strip() == "up" and os.path.ismount(where)
        p.send_signal(sig)
        p.wait(20)
        if sig == signal.SIGTERM:
            say(up and not os.path.ismount(where) and os.listdir(where) == [], title)
        else:
            rt = Runtime(data, demo=True)
            rt.start()
            try:
                rt.call(rt.engine.drive.mount(), 40)
                say(up and os.path.ismount(where), title)
                inside = subprocess.Popen(["sleep", "30"], cwd=where)
                began = time.monotonic()
                rt.call(rt.engine.drive.unmount(), 40)
                say(not os.path.ismount(where) and time.monotonic() - began < 5, f"unmounts while a program is in it, {time.monotonic() - began:.1f} s")
                inside.kill()
                (where / "mine.txt").write_text("x")
                try:
                    rt.call(rt.engine.drive.mount(), 40)
                    say(False, "mounted over the user's files")
                except OSError as e:
                    say("has files in it" in str(e), "refuses a folder that has files in it")
                (where / "mine.txt").unlink()
            finally:
                rt.stop()


def main() -> int:
    mb = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    with tempfile.TemporaryDirectory(prefix="vaultmesh-folder-", ignore_cleanup_errors=True, dir=os.environ.get("CHECK_DIR")) as t:
        tmp, root = Path(t).resolve() / "files", Path(t).resolve() / "mnt"
        tmp.mkdir()
        (tmp.parent / "out").mkdir()
        Config(tmp.parent / "data").update(label="TEST ONLY", mount_dir=str(root))
        rt = Runtime(tmp.parent / "data", demo=True)
        rt.start()
        try:
            rt.call(rt.engine.drive.mount(), 60)
            use(rt, tmp, root, mb)
        except Exception as e:  # noqa: BLE001
            say(False, repr(e))
        finally:
            for line in rt.engine.lines:
                if line["error"]:
                    print("      log:", line["text"][:300])
            began = time.monotonic()
            rt.call(rt.engine.drive.unmount(force=True), 40)
            say(not os.path.ismount(root) and time.monotonic() - began < 5, f"unmounted in {time.monotonic() - began:.1f} s")
            rt.stop()
        try:
            crash(tmp.parent)
        except Exception as e:  # noqa: BLE001
            say(False, f"crash check: {e!r}")
    print("FAILED" if bad else "ok")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
