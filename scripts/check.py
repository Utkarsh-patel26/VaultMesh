"""Lint and run every test file, each in its own process, at most four at a time.

    uv run python scripts/check.py
"""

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
    print(f"{'ok  ' if ok else 'FAIL'} {name:<16} {time.time() - start:5.1f} s  {last}", flush=True)
    if not ok:
        print(p.stdout[-6000:], p.stderr[-2000:])
    return ok


jobs = [("lint", "ruff", "check", "vaultmesh", "tests", "scripts")]
files = sorted((ROOT / "tests").glob("test_*.py"), key=lambda f: f.stem != "test_ui")  # slowest first
for f in files:
    parts = {"": []}
    if f.stem == "test_ui":  # every test starts its own browser, so parts run side by side
        parts = {" (files)": ["-k", "test_files or test_health"], " (safety)": ["-k", "test_safety or test_sign_in"],
                 " (rest)": ["-k", "not (test_files or test_health or test_safety or test_sign_in)"]}
    jobs += [(f.stem + label, "pytest", "-q", "--tb=short", str(f), *pick) for label, pick in parts.items()]
with ThreadPoolExecutor(4) as pool:
    results = list(pool.map(lambda j: run(*j), jobs))
sys.exit(0 if all(results) else 1)
