import subprocess
from pathlib import Path


def test_provider():
    folder = Path(__file__).resolve().parents[1] / "extensions/vscode"
    subprocess.run(["node", "provider.test.js"], cwd=folder, check=True, timeout=15)
