"""Checks the real app window with pretend storage. The interface tests use a normal browser, which behaves
differently from WebView2: it does not hold request bodies in memory.

    uv run python scripts/check_window.py          300 MB upload, then kill the browser and expect a new window
    uv run python scripts/check_window.py 2200     the same with a file that needs two parts
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview

from vaultmesh import desktop
from vaultmesh.runtime import Runtime

MB = 1 << 20
MOST_MEMORY = 600  # MB in the browser process; one whole 300 MB request needed 5400


def on_window(win, fn):
    from System import Func, Type
    win.native.Invoke(Func[Type](fn))


def browser_of(win) -> int:
    got = []
    on_window(win, lambda: got.append(int(win.native.browser.webview.CoreWebView2.BrowserProcessId)))
    return got[0]


def memory(pid: int) -> float:
    out = subprocess.run(["powershell", "-NoProfile", "-c", f"(Get-Process -Id {pid}).PrivateMemorySize64"],
                         capture_output=True, text=True).stdout.strip()
    return int(out) / MB if out else 0


def choose(win, file: Path) -> None:
    """Puts the file in the page's own file input, as the Upload button would."""
    from System import Action
    browser = win.native.browser

    def ask(method, args, then=None):
        task = browser.webview.CoreWebView2.CallDevToolsProtocolMethodAsync(method, json.dumps(args))
        if then:
            task.ContinueWith(Action[type(task)](lambda t: then(json.loads(t.Result))), browser.syncContextTaskScheduler)

    def start():
        ask("DOM.getDocument", {}, lambda doc: ask(
            "DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": "#pick"}, lambda node: ask(
                "DOM.setFileInputFiles", {"nodeId": node["nodeId"], "files": [str(file)]})))
    on_window(win, start)


def check(rt: Runtime, file: Path) -> str:
    while not (webview.windows and rt.server.on_quit):  # main() below limits the total time
        time.sleep(0.2)
    win = webview.windows[0]
    if not win.events.loaded.wait(40):
        return "the window did not load"
    time.sleep(1)
    pid, peak, began = browser_of(win), 0.0, time.monotonic()
    choose(win, file)
    while not (node := rt.engine.manifest.find("/" + file.name)):
        now = memory(pid)
        if not now:
            return "the browser died during the upload"
        peak = max(peak, now)
        if peak > MOST_MEMORY:
            return f"the browser used {peak:.0f} MB"
        if time.monotonic() - began > 30 + file.stat().st_size / MB / 15:
            return "the upload did not finish"
        time.sleep(0.3)
    if node.size != file.stat().st_size:
        return "the stored size is wrong"
    print(f"upload    {time.monotonic() - began:.0f} s, browser peak {peak:.0f} MB, {len(node.parts)} part(s)", flush=True)
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    time.sleep(8)
    if len(webview.windows) != 1 or webview.windows[0] is win:
        return "no new window after the browser died"
    if file.name not in webview.windows[0].evaluate_js("document.body.innerText"):
        return "the new window does not show the files"
    print("recovery  a new window opened and lists the file", flush=True)
    return ""


def main() -> int:
    problem = ["the check did not run"]
    with tempfile.TemporaryDirectory(prefix="vaultmesh-window-", ignore_cleanup_errors=True) as tmp:
        file = Path(tmp) / "big.bin"
        noise = os.urandom(MB)
        with open(file, "wb") as f:
            for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 300):
                f.write(i.to_bytes(8, "big") + noise[8:])
        rt = Runtime(Path(tmp) / "data", demo=True)
        rt.start()

        def work():
            try:
                problem[0] = check(rt, file)
            except Exception as e:  # noqa: BLE001
                problem[0] = repr(e)
            finally:
                rt.server.on_quit()
        threading.Thread(target=work, daemon=True).start()
        desktop.run(rt, False)
        rt.stop()
    print(f"FAILED: {problem[0]}" if problem[0] else "ok")
    return bool(problem[0])


if __name__ == "__main__":
    sys.exit(main())
