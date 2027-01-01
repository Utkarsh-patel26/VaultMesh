"""`vaultmesh quit`, which the installer uses: it returns only when the program is really gone."""

import json
import os
import subprocess
import sys
import time

from vaultmesh import runtime


def test_quit_waits_for_the_program(tmp_path):
    args = [sys.executable, "-m", "vaultmesh", "--demo", "--data", str(tmp_path)]
    p = subprocess.Popen([*args, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 40
        while not runtime.running(tmp_path, "autostart"):
            assert time.monotonic() < end and p.poll() is None
            time.sleep(0.2)
        assert subprocess.run([*args, "quit"], timeout=60).returncode == 0
        assert p.wait(1 if sys.platform == "win32" else 15) == 0  # on Windows it had ended before: its files are free
    finally:
        p.kill()
    assert subprocess.run([*args, "quit"], timeout=60).returncode == 0  # nothing runs


def test_a_program_that_stays(tmp_path, monkeypatch):
    (tmp_path / "running.json").write_text(json.dumps({"port": 1, "ticket": "", "pid": os.getpid()}))
    monkeypatch.setattr(runtime, "running", lambda root, action: True)
    assert not runtime.leave(tmp_path, 0.3)
