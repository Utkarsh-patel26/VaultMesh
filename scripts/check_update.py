"""A real packaged app updates itself and goes back: uv run python scripts/check_update.py OLD_APP_FOLDER RELEASE_FOLDER
Both must be built with the same test key. Works on the given app folder, so give it a copy. Only pretend storage is used."""

import http.client
import json
import subprocess
import sys
import time
from pathlib import Path

app, source = Path(sys.argv[1]).resolve(), str(Path(sys.argv[2]).resolve())
(app / "portable").touch()
note = app / "data-demo" / "running.json"


class Client:
    def __init__(self):
        n = json.loads(note.read_text("utf-8"))
        self.c = http.client.HTTPConnection("127.0.0.1", n["port"], timeout=60)
        self.c.request("GET", f"/?ticket={n['ticket']}")
        r = self.c.getresponse()
        r.read()
        self.head = {"Cookie": r.getheader("Set-Cookie").split(";")[0], "Content-Type": "application/json"}

    def ask(self, method, path, body=None):
        self.c.request(method, path, body, self.head)
        r = self.c.getresponse()
        data = r.read()
        assert r.status == 200, (path, r.status, data[:300])
        return data

    def do(self, action, **args):
        return json.loads(self.ask("POST", f"/api/do/{action}", json.dumps(args)))


def wait_for(version, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            c = Client()
            if f"VaultMesh {version}\n" in c.ask("GET", "/api/report").decode():
                return c
        except (OSError, ValueError, KeyError, AssertionError, http.client.HTTPException):
            pass
        time.sleep(0.5)
    raise SystemExit(f"FAILED {version} did not come up")


def main():
    old, new = sys.argv[3:5]
    subprocess.Popen([str(app / "VaultMesh.exe"), "--demo", "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    c = wait_for(old)
    c.ask("PUT", "/api/file?path=/mine.txt", b"precious")
    c.do("settings", update_from=source, update_auto=False)
    assert c.do("update-look", get=True)["newer"]
    print("ok     fetched and verified")
    began = time.monotonic()
    c.do("update-use", version=new)
    c = wait_for(new)
    assert c.ask("GET", "/api/file?path=/mine.txt") == b"precious"
    print(f"ok     runs as {new} after {time.monotonic() - began:.0f} s, with the same files and settings")
    c.do("update-use", version=old)
    c = wait_for(old)
    assert c.ask("GET", "/api/file?path=/mine.txt") == b"precious"
    print(f"ok     went back to {old}")
    c.do("settings", update_auto=True)
    c.do("quit")
    time.sleep(12)
    subprocess.Popen([str(app / "VaultMesh.exe"), "--demo", "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    c = wait_for(new)
    print(f"ok     quitting installed {new} by itself")
    c.do("quit")
    time.sleep(4)
    print("       in the app folder:", *sorted(p.name for p in app.iterdir()), "| versions:", *sorted(p.name for p in (app / "versions").iterdir()))


main()
