# Installers

`scripts/package.py` makes one file to give to somebody without the sources. Each system builds its own:

| System | File | Needs |
|---|---|---|
| Windows | `VaultMesh-Setup.exe` | Inno Setup 6 (`--inno path/to/ISCC.exe`) |
| Ubuntu, Debian | `VaultMesh-Linux.deb` | `dpkg-deb` |
| macOS, Apple silicon | `VaultMesh-Mac.dmg` | `gh workflow run check.yml --ref <branch> -f mac=true`, job `mac-app` |

Use an environment of its own, so nothing from development gets in:

```powershell
$env:UV_PROJECT_ENVIRONMENT="D:/builds/env"; uv sync --frozen --all-extras --no-dev --no-editable --python 3.13
uv pip install --python D:/builds/env "pyinstaller>=6,<7"
D:/builds/env/Scripts/python scripts/package.py . --inno "C:/path/to/ISCC.exe"
```

The Windows one installs for the current user, without an administrator. Installing over an older version and uninstalling first end the running
app (`VaultMesh quit`). Uninstalling keeps the settings and everything on Telegram. `VaultMesh.exe` opens the window; `vaultmesh-cli.exe` is the same
program for typed commands. None of the files is signed, so Windows and macOS warn at the first start. Everything is under the GPL, version 3, as is PyQt6 in the
Linux package: publish the source code of exactly the version you give away.

# Portable folder build

Build on the destination OS and architecture with Python 3.13, PyInstaller 6 and the project's runtime and desktop dependencies installed in an external build environment. From a fresh working directory outside the checkout set VAULTMESH_SOURCE to the absolute source root containing vaultmesh. Run

```text
python -B -m PyInstaller --distpath dist --workpath work /absolute/path/to/packaging/VaultMesh.spec
```

Copy the entire dist/VaultMesh folder. Keep _internal beside the executable. Put an empty file named portable next to the executable to use the sibling data directory. Without that marker normal settings apply. Explicit --data takes precedence and --demo uses a separate data-demo directory. Choose a writable, private location. Never redistribute a used data folder or put it in source control. Windows-protected settings may still be tied to the user and machine. The marker changes the data location only.

To exercise the real build from the repository, set VM_BUILD_OUT to a new absolute directory outside the checkout and run tests/test_vm_portable.py in the external build environment. It stages only sources and web assets and checks the frozen command's help output with and without the marker.

## Updates

Once, make your own signing key, outside the repository, and keep a copy in a safe place:

```text
uv run python scripts/release.py key D:/private/vaultmesh.key
```

This writes the public half to `vaultmesh/release_key.py`. Build after that. For every new version raise `__version__` in `vaultmesh/__init__.py` and
`version` in `pyproject.toml`, build, and sign:

```text
uv run python scripts/release.py make dist/VaultMesh D:/releases --key D:/private/vaultmesh.key --notes "What is new"
```

The two files it writes go into a folder all your computers reach, or behind an https address. Enter that in Settings, Updates. The app takes only
releases signed with this key, never an older one, and keeps the version before for going back. If a power failure interrupts the change, start
`versions/<new version>/VaultMesh.exe` by hand: it finishes the change. Windows itself knows nothing of this key; its SmartScreen warning at the
first start goes away only with a certificate you would have to buy.

`scripts/check_update.py` tries it with a real build and pretend storage.
