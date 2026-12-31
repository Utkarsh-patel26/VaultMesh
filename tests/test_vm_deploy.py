import configparser
import json
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def test_service():
    unit = configparser.ConfigParser(interpolation=None)
    unit.read(DEPLOY / "vaultmesh.service")
    assert unit["Service"]["ExecStart"].endswith("--port 8765 serve")
    assert unit["Service"]["StandardOutput"] == "null"
    assert unit["Service"]["UMask"] == "0077"


def test_container():
    dockerfile = (DEPLOY / "Dockerfile").read_text()
    assert "USER vaultmesh" in dockerfile
    assert "--port 8765 serve >/dev/null" in dockerfile
    assert "127.0.0.1:8765:127.0.0.1:8765" in (DEPLOY / "README.md").read_text()
    assert (DEPLOY / "Dockerfile.dockerignore").read_text().startswith("**")


@pytest.mark.skipif(not shutil.which("docker"), reason="Compose CLI unavailable")
def test_compose_config():
    raw = subprocess.check_output(["docker", "compose", "-f", str(DEPLOY / "compose.yaml"),
                                   "config", "--format", "json"])
    service = json.loads(raw)["services"]["vaultmesh"]
    assert service["network_mode"] == "host" and not service.get("ports")
    assert service["volumes"][0]["target"] == "/state"
