"""Command line entry point."""

import argparse
import asyncio
import getpass
import signal
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__, config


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
    sub.add_parser("quit", help="end the VaultMesh that is running")
    sub.add_parser("setup", help="download rclone")
    sub.add_parser("login", help="sign in to Telegram from this terminal, for computers without a screen")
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


async def login(e) -> int:
    """QR code or phone number, without a window."""
    import segno

    async def line(text: str, hidden: bool = False) -> str:
        return (await asyncio.to_thread(getpass.getpass if hidden else input, text)).strip()

    async def attempt(work) -> bool:
        try:
            await work
            return True
        except Exception as err:  # noqa: BLE001 - a wrong code or number: say so and ask again
            print(err, file=sys.stderr)
            return False
    if not (e.config["api_id"] and e.config["api_hash"]):
        print("Sign in at https://my.telegram.org/apps, open API development tools and create an app.")
        while not await attempt(e.set_app_key(await line("api_id: "), await line("api_hash (hidden): ", True))):
            pass
    phone = await line("Phone number with country code, or press Enter for a QR code: ")
    if phone:
        while not await attempt(e.begin_phone(phone)):
            phone = await line("Phone number with country code: ")
    else:
        await e.begin_qr()
        print("On your phone: Telegram, Settings, Devices, Link Desktop Device.")
    shown = None
    while e.status != "ready":
        if e.status == "qr" and e.qr and e.qr["url"] != shown:
            shown = e.qr["url"]
            segno.make(shown, error="l").terminal(compact=True)
        elif e.status == "code":
            await attempt(e.enter_code(await line("Code from Telegram: ")))
        elif e.status == "password":
            await attempt(e.enter_password(await line("Telegram password (hidden): ", True)))
        elif e.status == "signed-out":
            print(e.lines[-1]["text"] if e.lines else "Not signed in.", file=sys.stderr)
            return 1
        await asyncio.sleep(0.3)
    print(f"Signed in as {e.user['name']}. Start with: vaultmesh serve")
    return 0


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
        if args.command == "login" and e.status != "ready":
            return await login(e)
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
    given = sys.argv[1:] if argv is None else argv
    if given[:1] == ["--change"]:
        from . import updates
        return updates.helper(given[1:])
    if given[:1] == ["--send"]:  # the right-click menu of the packaged app
        from . import shellmenu
        return shellmenu.send(given[1:]) or 0
    args = parse(argv)
    if args.demo and args.data == config.home():
        args.data = args.data.with_name(args.data.name + "-demo")
    if args.command == "setup":
        from . import tools
        print(asyncio.run(tools.fetch_rclone(args.data, print)))
        if not tools.winfsp_installed():
            print(tools.fuse_help() or "WinFsp is still needed for the drive letter: winget install WinFsp.WinFsp")
        return 0

    from .runtime import Runtime, leave, running, send
    if args.command == "quit":  # for the installer
        if leave(args.data):
            return 0
        print("VaultMesh is still running.", file=sys.stderr)
        return 1
    if running(args.data, "show" if not args.command else "autostart"):
        if args.command == "put":
            try:
                send(args.data, args.source, args.path)
                print(f"Stored {args.path}")
                return 0
            except (OSError, ValueError, KeyError) as e:
                print(e, file=sys.stderr)
                return 1
        if args.command:
            print("VaultMesh is already running with this data folder. Quit it first.", file=sys.stderr)
            return 1
        return 0
    if args.command in ("ls", "put", "get", "check", "login"):
        try:
            return asyncio.run(one_shot(args))
        except Exception as e:  # noqa: BLE001
            print(e, file=sys.stderr)
            return 1

    from . import desktop
    rt = Runtime(args.data, args.demo, args.port)
    if sys.platform != "win32":
        leave_when_told(rt)
    plain = args.command == "serve" or args.browser or not desktop.available()
    if not plain:
        rt.windowed = True
        desktop.load()
    rt.begin()
    try:
        if plain:
            rt.wait()
            print(rt.server.url, flush=True)
            done = threading.Event()
            def quit_():
                rt.asked = True
                done.set()
            rt.server.on_quit = quit_
            rt.server.on_show = lambda: webbrowser.open(rt.server.url)
            if args.browser:
                webbrowser.open(rt.server.url)
            try:
                while not done.wait(0.5):
                    pass
            except KeyboardInterrupt:
                pass
        else:
            desktop.run(rt, args.hidden or config.peek(args.data, "start_hidden"))
            rt.wait()  # tells why, if it could not start
    finally:
        rt.stop()
    rt.engine.updates.leave(rt.asked, [a for a in given if a != "--hidden"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
