"""The window, the tray icon and starting with Windows."""

import sys
import threading
import time
from pathlib import Path

from .runtime import Runtime

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
ICON = Path(__file__).parent / "web" / "icon.png"


def _launch_command() -> str:
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}" --hidden'
    quiet = exe.with_name("pythonw.exe")
    return f'"{quiet if quiet.exists() else exe}" -m vaultmesh --hidden'


def autostart() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "VaultMesh")
            return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    if sys.platform != "win32":
        raise ValueError("Starting at sign-in is only available on Windows.")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "VaultMesh", 0, winreg.REG_SZ, _launch_command())
        else:
            try:
                winreg.DeleteValue(k, "VaultMesh")
            except FileNotFoundError:
                pass


def run(rt: Runtime, hidden: bool) -> None:
    import pystray
    import webview
    from PIL import Image

    webview.settings["ALLOW_DOWNLOADS"] = True
    quitting = threading.Event()
    window = None
    crashes: list[float] = []

    def open_window(hidden: bool = False):
        nonlocal window
        window = webview.create_window("VaultMesh", rt.server.url, width=1240, height=800, min_size=(760, 520),
                                       hidden=hidden, background_color="#18222c")
        mine = window
        window.events.closing += lambda: closing(mine)
        window.events.loaded += lambda: watch(mine)

    def watch(win):
        """WebView2 leaves an empty window behind when its browser dies. Notice that and start over."""
        if sys.platform != "win32" or getattr(win, "watched", False):
            return
        win.watched = True
        from System import Func, Type
        view = win.native.browser.webview

        def failed(_, args):
            kind = str(args.ProcessFailedKind)
            if kind in ("BrowserProcessExited", "RenderProcessExited") and win is window and not quitting.is_set():
                threading.Thread(target=recover, args=(win, kind), daemon=True).start()

        def attach():
            view.CoreWebView2.ProcessFailed += failed
        win.native.Invoke(Func[Type](attach))

    def recover(old, kind):
        now = time.monotonic()
        crashes[:] = [t for t in crashes if now - t < 60] + [now]
        again = len(crashes) <= 3
        rt.loop.call_soon_threadsafe(rt.engine.log, f"The window stopped working ({kind}). " + (
            "It was opened again; uploads that were running in it must be repeated." if again
            else "It keeps happening, so it stays closed. Quit from the tray icon and start VaultMesh again."), True)
        if again:
            open_window(hidden=not old.native.Visible)  # before the old one goes: the last window ends the app
            old.destroy()

    def show(*_):
        window.show()
        window.restore()

    def quit_(*_):
        threading.Thread(target=leave, daemon=True).start()  # may be called from the engine's own loop

    def leave():
        going = sum(t.kind == "up" and t.state == "active" for t in list(rt.engine.transfers.values()))
        if waiting := max(going, rt.engine.drive.unsaved()):
            show()
            if not window.create_confirmation_dialog("Files are still uploading", f"{waiting} file(s) are not on Telegram yet. "
                                                     "Quitting stops them. Quit anyway?"):
                return
        quitting.set()
        window.destroy()

    def closing(win):
        if quitting.is_set() or win is not window:
            return True
        win.hide()  # the drive keeps working from the tray
        return False

    def pick():
        got = window.create_file_dialog(webview.FileDialog.FOLDER)
        return got[0] if got else None

    open_window(hidden)
    rt.server.on_show, rt.server.on_quit, rt.server.on_pick_folder = show, quit_, pick
    tray = pystray.Icon("vaultmesh", Image.open(ICON), "VaultMesh", pystray.Menu(
        pystray.MenuItem("Open VaultMesh", show, default=True),
        pystray.MenuItem("Open drive", lambda: rt.engine.drive.open_in_files(), enabled=lambda _: bool(rt.engine.drive.mounted)),
        pystray.MenuItem("Quit", quit_)))
    tray.run_detached()
    try:
        webview.start()
    finally:
        tray.stop()
