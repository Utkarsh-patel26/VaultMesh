"""Lint and run every test file, each in its own process, several at a time.

    uv run python scripts/check.py
"""

import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent


sys.stdout.reconfigure(errors="replace")


def run(name: str, *args: str) -> bool:
    start = time.time()
    p = subprocess.run([sys.executable, "-m", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = p.returncode == 0
    last = (p.stdout.strip().splitlines() or [""])[-1]
    print(f"{'ok  ' if ok else 'FAIL'} {name:<27} {time.time() - start:5.1f} s  {last}", flush=True)
    if not ok:
        print(p.stdout[-6000:], p.stderr[-2000:])
    return ok


files = sorted((ROOT / "tests").glob("test_*.py"))
ui = ROOT / "tests" / "test_ui.py"
others = [("lint", "ruff", "check", "vaultmesh", "tests", "scripts")]
others += [(f.stem, "pytest", "-q", "--tb=short", str(f)) for f in files if f != ui]
browsers = [("ui: " + t[5:27], "pytest", "-q", "--tb=short", f"{ui}::{t}")
            for t in re.findall(r"^async def (test_\w+)", ui.read_text("utf-8"), re.M)]
# Browsers need memory: more than two at a time is slower on a computer that has little of it free.
with ThreadPoolExecutor(2) as a, ThreadPoolExecutor(3) as b:
    work = [a.submit(run, *j) for j in browsers] + [b.submit(run, *j) for j in others]
    results = [w.result() for w in work]
print("everything passed" if all(results) else f"{results.count(False)} of {len(results)} failed")
sys.exit(0 if all(results) else 1)
