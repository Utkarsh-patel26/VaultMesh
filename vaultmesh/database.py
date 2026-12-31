"""The local database, encrypted at rest with a key that config.py keeps with the other secrets."""

import sqlite3
from pathlib import Path

import apsw

HEADER = b"SQLite format 3\0"


class Unreadable(OSError):
    """The file cannot be opened with this key."""


def _open(path: str, key: str | None) -> apsw.Connection:
    db = apsw.Connection(path)
    db.set_busy_timeout(5000)
    if key:
        db.pragma("hexkey", key)
    return db


def connect(path: Path | str, key: str | None = None) -> apsw.Connection:
    """Open the database, encrypting one that was written before there was a key."""
    file = Path(path)
    if key and str(path) != ":memory:" and file.exists() and file.stat().st_size:
        with open(file, "rb") as f:
            plain = f.read(16) == HEADER
        if plain:
            _encrypt(file, key)
    try:
        db = _open(str(path), key)
        db.execute("SELECT count(*) FROM sqlite_master").fetchall()
        return db
    except (apsw.NotADBError, apsw.CorruptError) as e:
        db.close()
        raise Unreadable("The saved file list on this computer could not be opened.") from e


def _encrypt(file: Path, key: str) -> None:
    """Works on a copy, which replaces the original only after it was read back completely."""
    new = file.with_name(file.name + ".new")
    new.unlink(missing_ok=True)
    source = sqlite3.connect(file)
    try:
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        source.execute("VACUUM INTO ?", (str(new),))
        tables = [r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        want = {t: source.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        source.close()
    db = _open(str(new), None)
    db.pragma("hexrekey", key)
    db.close()
    db = _open(str(new), key)
    good = db.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and all(
        db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] == n for t, n in want.items())
    db.close()
    if not good:
        new.unlink()
        raise OSError("The file list could not be encrypted. It was left as it was.")
    for extra in ("-wal", "-shm"):
        file.with_name(file.name + extra).unlink(missing_ok=True)
    new.replace(file)
