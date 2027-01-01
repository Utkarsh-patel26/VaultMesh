"""Build the app for people without the sources, on the system it is for.

    python scripts/package.py OUT [--inno ISCC.exe]

Windows: VaultMesh-Setup.exe. Ubuntu and Debian: VaultMesh-Linux.deb. macOS: VaultMesh-Mac.dmg.
Run it with a Python that has the project's dependencies and PyInstaller; see packaging/README.md. Work files go to a temporary folder."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vaultmesh import __version__  # noqa: E402

# What Qt and its browser load from the system. Names ending in t64 are those since Ubuntu 24.04 and Debian 13.
NEEDS = ("fuse3, libstdc++6, libgcc-s1, zlib1g, libzstd1, libbrotli1, libexpat1, libudev1, libdbus-1-3, libfontconfig1, libfreetype6, libgssapi-krb5-2, "
         "libglib2.0-0t64 | libglib2.0-0, libasound2t64 | libasound2, libnss3, libegl1, libgl1, libgbm1, libx11-6, libx11-xcb1, libxcomposite1, "
         "libxdamage1, libxext6, libxfixes3, libxrandr2, libxtst6, libxkbcommon0, libxkbcommon-x11-0, libxkbfile1, libwayland-client0, "
         "libwayland-cursor0, libwayland-egl1, libxcb-cursor0, libxcb-dri3-0, libxcb-glx0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, "
         "libxcb-randr0, libxcb-render-util0, libxcb-shape0, libxcb-sync1, libxcb-util1, libxcb-xfixes0, libxcb-xkb1")
MENU = """[Desktop Entry]
Type=Application
Name=VaultMesh
Comment=Your own storage drive, kept in your own Telegram account
Exec=/opt/vaultmesh/VaultMesh
Icon=vaultmesh
Terminal=false
Categories=Utility;
"""


def run(*args, **more) -> None:
    subprocess.run([str(a) for a in args], check=True, **more)


def build(work: Path) -> Path:
    env = os.environ | {"VAULTMESH_SOURCE": str(ROOT), "PYINSTALLER_CONFIG_DIR": str(work / "cache"), "PYTHONDONTWRITEBYTECODE": "1"}
    run(sys.executable, "-m", "PyInstaller", "--log-level", "WARN", "--distpath", work / "dist", "--workpath", work / "work",
        ROOT / "packaging/VaultMesh.spec", cwd=work, env=env)
    return work / "dist"


def windows(app: Path, out: Path, inno: str) -> Path:
    run(inno, "/Q", f"/DVersion={__version__}", f"/DSource={app}", f"/DOut={out}", ROOT / "packaging/VaultMesh.iss")
    return out / "VaultMesh-Setup.exe"


def debian(app: Path, out: Path, work: Path) -> Path:
    tree = work / "deb"
    shutil.copytree(app, tree / "opt/vaultmesh", symlinks=True)
    for folder in ("DEBIAN", "usr/bin", "usr/share/doc/vaultmesh", "usr/share/applications", "usr/share/icons/hicolor/256x256/apps"):
        (tree / folder).mkdir(parents=True)
    (tree / "usr/bin/vaultmesh").symlink_to("/opt/vaultmesh/VaultMesh")
    (tree / "usr/share/applications/vaultmesh.desktop").write_text(MENU)
    shutil.copyfile(ROOT / "vaultmesh/web/icon.png", tree / "usr/share/icons/hicolor/256x256/apps/vaultmesh.png")
    shutil.copyfile(ROOT / "LICENSE", tree / "usr/share/doc/vaultmesh/copyright")
    machine = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    size = sum(p.stat().st_size for p in tree.rglob("*") if p.is_file() and not p.is_symlink()) >> 10
    (tree / "DEBIAN/control").write_text(
        f"Package: vaultmesh\nVersion: {__version__}\nArchitecture: {machine}\nMaintainer: Utkarsh Patel\nInstalled-Size: {size}\n"
        f"Depends: {NEEDS}\nSection: utils\nPriority: optional\n"
        "Description: Your own storage drive, kept in your own Telegram account\n")
    parcel = out / "VaultMesh-Linux.deb"
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", tree, parcel)
    return parcel


def mac(dist: Path, out: Path, work: Path) -> Path:
    stage = work / "dmg"
    stage.mkdir()
    shutil.copytree(dist / "VaultMesh.app", stage / "VaultMesh.app", symlinks=True)
    (stage / "Applications").symlink_to("/Applications")
    parcel = out / "VaultMesh-Mac.dmg"
    run("hdiutil", "create", "-volname", "VaultMesh", "-srcfolder", stage, "-ov", "-format", "UDZO", parcel)
    return parcel


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("out", type=Path)
    p.add_argument("--inno", default="ISCC.exe", help="the compiler of Inno Setup 6")
    p.add_argument("--keep", type=Path, help="also copy the plain app folder here")
    a = p.parse_args()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:
        work = Path(t)
        dist = build(work)
        if a.keep:
            shutil.copytree(dist, a.keep, symlinks=True)
        made = windows(dist / "VaultMesh", out, a.inno) if sys.platform == "win32" else \
            mac(dist, out, work) if sys.platform == "darwin" else debian(dist / "VaultMesh", out, work)
    print(f"Made {made} ({made.stat().st_size >> 20} MB)")


if __name__ == "__main__":
    main()
