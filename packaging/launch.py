"""Set the data default before any part of the program imports config."""

import os
import sys
from pathlib import Path


def configure(executable, environ):
    folder = Path(executable).resolve().parent
    if folder.parent.name == "versions":  # a copy kept for updates, started by hand: it belongs to the app around it
        folder = folder.parent.parent
    if (folder / "portable").is_file():
        environ["VAULTMESH_HOME"] = str(folder / "data")


if __name__ == "__main__":
    configure(sys.executable, os.environ)
    here = Path(sys.executable).resolve().parent
    if here.parent.name == "versions" and (here.parent / ".change.json").exists() and sys.argv[1:2] != ["--change"]:
        from vaultmesh.updates import change

        change(here.parent.parent, here.name, "0.0")  # an update was cut off, by a power failure for example: finish it
    from vaultmesh.__main__ import main

    sys.exit(main())
