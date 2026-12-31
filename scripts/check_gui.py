"""Opens the real window with a pretend account on Linux or macOS, hides it, brings it back and quits.

    uv run python scripts/check_gui.py [screenshot.png]    the screenshot needs macOS or Qt
"""

import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview

from vaultmesh import desktop
from vaultmesh.runtime import Runtime

steps = []


def drive(rt: Runtime) -> None:
    window = webview.windows[0]
    try:
        assert window.events.loaded.wait(30), "the page did not load"
        steps.append("loaded")
        time.sleep(3)
        if len(sys.argv) > 1:
            if sys.platform == "darwin":
                subprocess.run(["screencapture", "-x", sys.argv[1]], timeout=20)
            else:
                from webview.platforms.qt import BrowserView
                view = next(iter(BrowserView.instances.values()))
                desktop.on_qt_thread(lambda: view.grab().save(sys.argv[1]))
        window.hide()
        time.sleep(1)
        rt.server.on_show()
        time.sleep(1)
        steps.append("hidden and shown")
    except Exception as e:  # noqa: BLE001
        print("FAILED", repr(e))
    rt.server.on_quit()


def main() -> int:
    if not desktop.available():
        print("FAILED there is no display")
        return 1
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        rt = Runtime(Path(t) / "data", demo=True)
        rt.start()
        threading.Timer(1, drive, [rt]).start()
        desktop.run(rt, False)
        steps.append("quit")
        for line in rt.engine.lines:
            print("      log:", line["text"][:200])
        rt.stop()
    print(", ".join(steps))
    return steps != ["loaded", "hidden and shown", "quit"]


if __name__ == "__main__":
    sys.exit(main())
