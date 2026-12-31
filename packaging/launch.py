"""Set the data default before any part of the program imports config."""

import os
import sys
from pathlib import Path


def configure(executable, environ):
    folder = Path(executable).resolve().parent
    if (folder / "portable").is_file():
        environ["VAULTMESH_HOME"] = str(folder / "data")


if __name__ == "__main__":
    configure(sys.executable, os.environ)
    from vaultmesh.__main__ import main

    sys.exit(main())
