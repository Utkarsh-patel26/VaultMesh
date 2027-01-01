# Build from an external working directory with VAULTMESH_SOURCE pointing to a source checkout.
import os
import sys
from pathlib import Path

here = Path(SPECPATH)
root = Path(os.environ.get("VAULTMESH_SOURCE", here.parent)).resolve()
web = root / "vaultmesh" / "web"
assets = [(str(web), "vaultmesh/web"), (str(here.parent / "LICENSE"), ".")]
languages = here.parent / "vaultmesh" / "web" / "languages"
if languages.is_dir() and not (web / "languages").is_dir():
    assets.append((str(languages), "vaultmesh/web/languages"))

icons = here.parent / "shell/overlay/build/VaultMeshIcons.dll"

analysis = Analysis(
    [str(here / "launch.py")],
    pathex=[str(root)],
    datas=assets,
    binaries=[(str(icons), ".")] if icons.is_file() else [],
    hiddenimports=["av", "pypdf", "webview", "pystray", "cryptg", "watchfiles", "apsw"]
    + (["webview.platforms.qt", "qtpy", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebChannel"] if sys.platform.startswith("linux") else []),
    excludes=["pytest", "tkinter"],
)
if sys.platform.startswith("linux"):  # the system's own libraries fit only this release of it: the package asks for them instead
    analysis.binaries = [b for b in analysis.binaries if not str(b[1]).startswith(("/usr/lib", "/lib", "/usr/share"))]
pyz = PYZ(analysis.pure)
icon = str(web / "icon.ico") if os.name == "nt" else None
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="VaultMesh", console=True, hide_console="hide-early" if os.name == "nt" else None, upx=False, icon=icon)
programs = [exe]
if os.name == "nt":  # the same without a console, for the icons and for starting at sign-in: no black window flashes up
    programs.append(EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="VaultMesh", console=False, upx=False, icon=icon))
bundle = COLLECT(*programs, analysis.binaries, analysis.datas, name="VaultMesh", upx=False)
if sys.platform == "darwin":
    app = BUNDLE(bundle, name="VaultMesh.app", bundle_identifier="app.vaultmesh", info_plist={"LSUIElement": False, "NSHighResolutionCapable": True})
