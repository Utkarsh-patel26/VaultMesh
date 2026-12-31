"""Keys for other programs on this computer. Only a hash is stored; the key itself is shown once."""

import hashlib
import hmac
import secrets
import time

READ = {"list", "file", "versions", "health", "state", "metrics", "document"}
WRITE = {"mkdir", "move", "copy", "delete", "restore", "revert", "sync", "backup_now", "verify", "pause", "priority"}


def make(name: str, write: bool) -> tuple[str, dict]:
    key = "stow_" + secrets.token_urlsafe(32)
    return key, {"id": secrets.token_hex(4), "name": name.strip()[:60] or "Program", "write": bool(write), "at": time.time(),
                 "hash": hashlib.sha256(key.encode()).hexdigest()}


def find(keys: list[dict], header: str) -> dict | None:
    kind, _, key = header.partition(" ")
    mark = hashlib.sha256(key.strip().encode()).hexdigest()
    return next((k for k in keys if kind.lower() == "bearer" and hmac.compare_digest(k["hash"], mark)), None)


def allowed(key: dict, method: str, path: str) -> bool:
    what = path.removeprefix("/api/")
    if method in ("GET", "HEAD"):
        return what in READ
    return key["write"] and (method == "PUT" and what == "file"
                             or method == "POST" and what.startswith("do/") and what[3:].replace("-", "_") in WRITE)
