"""Command line entry point."""

import argparse
import asyncio
import signal
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__, config, tools


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def parse(argv=None):
    p = argparse.ArgumentParser("vaultmesh", description="A drive kept aboard your own Telegram account.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--data", type=Path, help="data folder (default: %(default)s)", default=config.home())
    p.add_argument("--demo", action="store_true", help="no account needed: keeps everything in a local folder")
    p.add_argument("--browser", action="store_true", help="use the default browser instead of a window")
    p.add_argument("--hidden", action="store_true", help="start in the tray")
    p.add_argument("--port", type=int, default=0, help="fixed port for the local server")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("serve", help="run without a window and print the address")
    sub.add_parser("setup", help="download rclone")
    c = sub.add_parser("ls", help="list a folder")
    c.add_argument("path", nargs="?", default="/")
    c = sub.add_parser("put", help="upload a file")
    c.add_argument("source", type=Path)
    c.add_argument("path")
    c = sub.add_parser("get", help="download a file")
    c.add_argument("path")
    c.add_argument("target", type=Path)
    sub.add_parser("check", help="look for files whose messages were deleted on Telegram")
    return p.parse_args(argv)


async def one_shot(args) -> int:
    from .engine import Engine
    e = Engine(args.data, args.demo)
    try:
        if args.command == "ls":
            for n in e.manifest.children(e.manifest.need(args.path).id):
                print(f"{'folder' if n.is_dir else human(n.size):>10}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(n.mtime))}  {n.name}")
            return 0
        e.config._data["auto_mount"] = False  # for this run only; nothing below saves it back
        await e.start()
        if e._login:
            await e._login
        if e.status != "ready":
            print("Not signed in. Start VaultMesh and sign in first.", file=sys.stderr)
            return 1
        if args.command == "put":
            async def source():
                with open(args.source, "rb") as f:
                    while chunk := await asyncio.to_thread(f.read, 1 << 20):
                        yield chunk
            st = args.source.stat()
            await e.receive(args.path, source(), st.st_size, st.st_mtime)
            print(f"Stored {args.path}")
        elif args.command == "get":
            n = e.manifest.need(args.path)
            tmp = args.target.with_name(args.target.name + ".partial")
            with open(tmp, "wb") as f:
                async for chunk in e.read(n, 0, n.size):
                    f.write(chunk)
            tmp.replace(args.target)
            print(f"Saved {args.target}")
        elif args.command == "check":
            gone = await e.harbor.notice_deletions()
            print("\n".join(gone) or "Everything is in place.")
        return 0
    finally:
        await e.stop()


def leave_when_told(rt) -> None:
    """Quit properly on SIGTERM and SIGHUP, so no dead folder stays mounted after signing out. Must run before the drive
    exists, or libfuse takes these signals and stops only the drive. A thread listens because Python runs handlers on
    the main thread, which a window toolkit may keep busy."""
    ours, theirs = socket.socketpair()
    theirs.setblocking(False)
    signal.set_wakeup_fd(theirs.fileno())
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, lambda *_: None)

    def listen():
        while got := ours.recv(1):
            if got[0] in (signal.SIGTERM, signal.SIGHUP) and rt.server and rt.server.on_quit:
                rt.server.on_quit()
    threading.Thread(target=listen, daemon=True).start()
    rt.signals = theirs  # kept open


def main(argv=None) -> int:
    args = parse(argv)
    if args.demo and args.data == config.home():
        args.data = args.data.with_name(args.data.name + "-demo")
    if args.command == "setup":
        print(asyncio.run(tools.fetch_rclone(args.data, print)))
        if not tools.winfsp_installed():
            print(tools.fuse_help() or "WinFsp is still needed for the drive letter: winget install WinFsp.WinFsp")
        return 0

    from .runtime import Runtime, running
    if running(args.data, "show" if not args.command else "autostart"):
        if args.command:
            print("VaultMesh is already running with this data folder. Quit it first.", file=sys.stderr)
            return 1
        return 0
    if args.command in ("ls", "put", "get", "check"):
        try:
            return asyncio.run(one_shot(args))
        except Exception as e:  # noqa: BLE001
            print(e, file=sys.stderr)
            return 1

    from . import desktop
    rt = Runtime(args.data, args.demo, args.port)
    if sys.platform != "win32":
        leave_when_told(rt)
    rt.start()
    try:
        if args.command == "serve" or args.browser or not desktop.available():
            print(rt.server.url, flush=True)
            done = threading.Event()
            rt.server.on_quit = done.set
            rt.server.on_show = lambda: webbrowser.open(rt.server.url)
            if args.browser:
                webbrowser.open(rt.server.url)
            try:
                while not done.wait(0.5):
                    pass
            except KeyboardInterrupt:
                pass
        else:
            desktop.run(rt, args.hidden or rt.engine.config["start_hidden"])
    finally:
        rt.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
