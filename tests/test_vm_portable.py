import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "packaging"


def test_marker(tmp_path):
    configure = runpy.run_path(str(PACK / "launch.py"))["configure"]
    env = {"VAULTMESH_HOME": "original"}
    exe = tmp_path / "app.exe"
    configure(exe, env)
    assert env["VAULTMESH_HOME"] == "original"
    (tmp_path / "portable").touch()
    configure(exe, env)
    assert Path(env["VAULTMESH_HOME"]) == tmp_path / "data"
    assert not (tmp_path / "data").exists()


@pytest.mark.skipif(not os.environ.get("VM_BUILD_OUT"), reason="Choose a fresh external build folder")
def test_folder_build():
    out = Path(os.environ["VM_BUILD_OUT"]).resolve()
    assert not out.is_relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=False)
    stage = out / "src"
    core = ROOT / ".claude/worktrees/core/vaultmesh"
    source = core if core.is_dir() else ROOT / "vaultmesh"
    for path in [*source.glob("*.py"), *(source / "carrier").glob("*.py"), *(source / "web").glob("*")]:
        if path.is_file() and path.suffix in {".py", ".html", ".js", ".css", ".png", ".svg"}:
            target = stage / "vaultmesh" / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    env = os.environ | {"VAULTMESH_SOURCE": str(stage), "PYINSTALLER_CONFIG_DIR": str(out / "cache"),
                        "VAULTMESH_HOME": str(out / "ordinary"), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, "-B", "-m", "PyInstaller", "--log-level", "WARN",
                    "--distpath", str(out / "dist"), "--workpath", str(out / "work"),
                    str(PACK / "VaultMesh.spec")], check=True, cwd=out, env=env, timeout=480)
    app = out / "dist/VaultMesh"
    exe = app / ("VaultMesh.exe" if sys.platform == "win32" else "VaultMesh")
    assert (app / "_internal/vaultmesh/web/index.html").is_file()
    assert (app / "_internal/vaultmesh/web/languages/hi.json").is_file()
    for folder in [out / "ordinary", app / "data"]:
        if folder.parent == app:
            (app / "portable").touch()
        help_text = subprocess.check_output([str(exe), "--help"], cwd=out, env=env, text=True, timeout=30)
        assert str(folder).replace(" ", "") in "".join(help_text.split())
        assert not folder.exists()
