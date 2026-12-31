"""Lint and run every test file, each in its own process, at most four at a time.

    uv run python scripts/check.py
"""

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent


def run(name: str, *args: str) -> bool:
    start = time.time()
    p = subprocess.run([sys.executable, "-m", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = p.returncode == 0
    last = (p.stdout.strip().splitlines() or [""])[-1]
    print(f"{'ok  ' if ok else 'FAIL'} {name:<18} {time.time() - start:5.1f} s  {last}", flush=True)
    if not ok:
        print(p.stdout[-6000:], p.stderr[-2000:])
    return ok


jobs = [("lint", "ruff", "check", "vaultmesh", "tests", "scripts")]
jobs += [(f.stem, "pytest", "-q", "--tb=short", str(f)) for f in sorted((ROOT / "tests").glob("test_*.py"))]
with ThreadPoolExecutor(4) as pool:
    results = list(pool.map(lambda j: run(*j), jobs))
sys.exit(0 if all(results) else 1)
