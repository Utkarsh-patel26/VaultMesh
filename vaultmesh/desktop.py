"""The window and the tray icon."""

import importlib.util
import os
import sys
import threading
import time
from pathlib import Path

from .runtime import Runtime

ICON = Path(__file__).parent / "web" / "icon.png"


def available() -> bool:
    """Whether a window can be shown at all. A Linux server has no display."""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return importlib.util.find_spec("webview") is not None


def once(fn):
    """For events that fire on every page load."""
    fired = threading.Event()

    def run():
        if not fired.is_set():
            fired.set()
            fn()
    return run


def on_qt_thread(fn) -> None:
    from qtpy.QtCore import QObject, Signal
    from qtpy.QtWidgets import QApplication

    class Messenger(QObject):
        sent = Signal()

        def run(self):
            fn()
            self.deleteLater()
    app = QApplication.instance()
    m = Messenger()
    m.moveToThread(app.thread())
    m.sent.connect(m.run)
    app.vaultmesh_messenger = m  # kept alive until it has run
    m.sent.emit()


def _qt_tray(rt: Runtime, show, quit_) -> None:
    """On Linux pystray has no menu without extra system packages, and Qt is there anyway. Runs on Qt's own thread."""
    from qtpy.QtGui import QIcon
    from qtpy.QtWidgets import QApplication, QMenu, QSystemTrayIcon
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return _no_tray(rt, "the desktop does not offer one")
    app = QApplication.instance()
    app.vaultmesh_menu, app.vaultmesh_tray = menu, tray = QMenu(), QSystemTrayIcon(QIcon(str(ICON)), app)  # kept alive
    menu.addAction("Open VaultMesh", show)
    menu.addAction("Open drive", lambda: rt.engine.drive.mounted and rt.engine.drive.open_in_files())
    menu.addAction("Quit", quit_)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda why: why == QSystemTrayIcon.ActivationReason.Trigger and show())
    tray.show()


def _no_tray(rt: Runtime, why: str) -> None:
    rt.loop.call_soon_threadsafe(rt.engine.log, f"No tray icon here ({why}). Closing the window keeps VaultMesh running. "
                                 "Start it again to bring the window back, or quit from Settings.")


def _tray(rt: Runtime, window, show, quit_):
    """None where there is no tray, as on plain GNOME."""
    if sys.platform.startswith("linux"):
        window.events.loaded += once(lambda: on_qt_thread(lambda: _qt_tray(rt, show, quit_)))
        return None
    try:
        import pystray
        from PIL import Image
        tray = pystray.Icon("vaultmesh", Image.open(ICON), "VaultMesh", pystray.Menu(
            pystray.MenuItem("Open VaultMesh", show, default=True),
            pystray.MenuItem("Open drive", lambda: rt.engine.drive.open_in_files(), enabled=lambda _: bool(rt.engine.drive.mounted)),
            pystray.MenuItem("Quit", quit_)))
        tray.run_detached()
        return tray
    except Exception as e:  # noqa: BLE001 - each desktop fails in its own way, and the app works without a tray
        return _no_tray(rt, type(e).__name__)


def run(rt: Runtime, hidden: bool) -> None:
    import webview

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
        rt.asked = True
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
    tray = _tray(rt, window, show, quit_)
    try:
        # GTK would be tried first, but Qt is what this app installs.
        webview.start(gui="qt" if sys.platform.startswith("linux") else None)
    finally:
        if tray:
            tray.stop()
