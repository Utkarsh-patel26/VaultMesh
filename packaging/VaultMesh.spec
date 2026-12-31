# Build from an external working directory with VAULTMESH_SOURCE pointing to a source checkout.
import os
from pathlib import Path

here = Path(SPECPATH)
root = Path(os.environ.get("VAULTMESH_SOURCE", here.parent)).resolve()
web = root / "vaultmesh" / "web"
assets = [(str(web), "vaultmesh/web")]
languages = here.parent / "vaultmesh" / "web" / "languages"
if languages.is_dir() and not (web / "languages").is_dir():
    assets.append((str(languages), "vaultmesh/web/languages"))

icons = here.parent / "shell/overlay/build/VaultMeshIcons.dll"

analysis = Analysis(
    [str(here / "launch.py")],
    pathex=[str(root)],
    binaries=[],
    datas=assets,
    binaries=[(str(icons), ".")] if icons.is_file() else [],
    hiddenimports=["av", "pypdf", "webview", "pystray", "cryptg", "watchfiles", "apsw"],
    excludes=["pytest", "tkinter"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="VaultMesh", console=True, hide_console="hide-early" if os.name == "nt" else None, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="VaultMesh", upx=False)
