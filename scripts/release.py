"""Make a signed release of the packaged app.

    uv run python scripts/release.py key  D:/somewhere/private/vaultmesh.key     once; keep a copy of that file in a safe place
    uv run python scripts/release.py make D:/builds/dist/VaultMesh D:/releases --key D:/somewhere/private/vaultmesh.key --notes "What is new"

Put the two files it writes into a folder or behind an https address, and enter that in the app under Settings, Updates.
Whoever has the key file can give your computers any program. If it is lost, existing installations take no more updates."""

import argparse
import base64
import getpass
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.hazmat.primitives import serialization as ser  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from vaultmesh import __version__, release_key, updates  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def public(key) -> str:
    return base64.b64encode(key.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)).decode()


def new_key(file: Path, word: str) -> str:
    file = file.resolve()
    if any((p / ".git").exists() for p in file.parents):
        raise SystemExit("Keep the key outside of any repository.")
    key = Ed25519PrivateKey.generate()
    lock = ser.BestAvailableEncryption(word.encode()) if word else ser.NoEncryption()
    with open(file, "xb") as f:  # never over an existing one
        f.write(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, lock))
    return public(key)


def pack(app: Path, out: Path, key, version: str = __version__, notes: str = "") -> Path:
    if not (app / updates.exe_name()).is_file():
        raise SystemExit(f"{app} does not hold {updates.exe_name()}.")
    out.mkdir(parents=True, exist_ok=True)
    parcel = out / f"VaultMesh-{version}-{updates.system()}.zip"
    with zipfile.ZipFile(parcel, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(app.rglob("*")):
            top = p.relative_to(app).parts[0].lower()
            if p.is_file() and top not in updates.OWNERS and not top.startswith(("data", ".")):  # never somebody's files
                z.write(p, p.relative_to(app).as_posix())
    with open(parcel, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    updates.number(version)
    text = json.dumps({"version": version, "system": updates.system(), "file": parcel.name, "size": parcel.stat().st_size, "sha256": digest,
                       "date": time.strftime("%Y-%m-%d"), "notes": notes})
    box = {"payload": text, "signature": base64.b64encode(key.sign(updates.SIGNED + text.encode())).decode()}
    updates.opened(json.dumps(box).encode(), public(key))
    updates._write(out / updates.notice(), box)  # last, so nobody sees a notice without its zip
    return parcel


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="do", required=True)
    c = sub.add_parser("key")
    c.add_argument("file", type=Path)
    c = sub.add_parser("make")
    c.add_argument("app", type=Path)
    c.add_argument("out", type=Path)
    c.add_argument("--key", type=Path, required=True)
    c.add_argument("--notes", default="")
    a = p.parse_args()
    if a.do == "key":
        word = getpass.getpass("A passphrase for the key file (empty for none): ")
        if word and word != getpass.getpass("Again: "):
            raise SystemExit("They differ. Nothing was made.")
        pub = new_key(a.file, word)
        f = ROOT / "vaultmesh" / "release_key.py"
        f.write_text(f.read_text("utf-8").split("KEY =")[0] + f'KEY = "{pub}"\n', "utf-8", newline="\n")
        print(f"Made {a.file}. Its public half is in {f.name}: build the app again, so it accepts your releases.")
        return
    raw = a.key.read_bytes()
    try:
        key = ser.load_pem_private_key(raw, None)
    except TypeError:
        key = ser.load_pem_private_key(raw, getpass.getpass("Passphrase of the key file: ").encode())
    if public(key) != release_key.KEY:
        raise SystemExit("That is not the key this app knows. Its installations would refuse the release.")
    print(f"Made {pack(a.app, a.out, key, notes=a.notes)}")


if __name__ == "__main__":
    main()
