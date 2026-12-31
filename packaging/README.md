# Portable folder build

Build on the destination OS and architecture with Python 3.13, PyInstaller 6 and the project's runtime and desktop dependencies installed in an external build environment. From a fresh working directory outside the checkout set VAULTMESH_SOURCE to the absolute source root containing vaultmesh. Run

```text
python -B -m PyInstaller --distpath dist --workpath work /absolute/path/to/packaging/VaultMesh.spec
```

Copy the entire dist/VaultMesh folder. Keep _internal beside the executable. Put an empty file named portable next to the executable to use the sibling data directory. Without that marker normal settings apply. Explicit --data takes precedence and --demo uses a separate data-demo directory. Choose a writable, private location. Never redistribute a used data folder or put it in source control. Windows-protected settings may still be tied to the user and machine. The marker changes the data location only.

To exercise the real build from the repository, set VM_BUILD_OUT to a new absolute directory outside the checkout and run tests/test_vm_portable.py in the external build environment. It stages only sources and web assets and checks the frozen command's help output with and without the marker.
