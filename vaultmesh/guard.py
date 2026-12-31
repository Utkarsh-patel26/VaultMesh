"""Watches what happens to the drive: mass encryption by malware, and secrets stored unsealed."""

import math
import re
import time
from collections import Counter
from collections.abc import AsyncIterator

from .cargo import Locked

WINDOW = 300         # seconds
LIMIT = 12           # different files changed suspiciously within the window
SAMPLE = 64 * 1024

MAGIC = {ext: sig for exts, sig in (
    ("zip docx xlsx pptx odt ods odp epub jar apk", (0, b"PK")), ("jpg jpeg", (0, b"\xff\xd8")), ("png", (0, b"\x89PNG")),
    ("gif", (0, b"GIF8")), ("pdf", (0, b"%PDF")), ("doc xls ppt msi", (0, b"\xd0\xcf\x11\xe0")), ("7z", (0, b"7z\xbc\xaf")),
    ("rar", (0, b"Rar!")), ("mp4 m4a mov", (4, b"ftyp")), ("psd", (0, b"8BPS")), ("wav avi webp", (0, b"RIFF")),
) for ext in exts.split()}
PLAIN = set("txt md csv json xml html css js ts py java c h cpp cs go rs sql log ini yml yaml toml rtf svg tex".split())
KNOWN = PLAIN | set(MAGIC) | set("mp3 mkv flac heic tif tiff bmp raw db sqlite gz tar iso exe dll".split())

SECRET_NAMES = re.compile(r"^(\.env(\..+)?|id_(rsa|dsa|ecdsa|ed25519)|\.netrc|\.pgpass|\.git-credentials|credentials\.json"
                          r"|.+\.(pfx|p12|jks|keystore|ovpn))$", re.I)
TEMPLATES = re.compile(r"\.(example|sample|template|dist)$", re.I)
SECRET_TEXT = [(re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
               (re.compile(rb"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "an AWS access key"),
               (re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{36,}\b"), "a GitHub token"),
               (re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{20,}"), "a Slack token")]


class Frozen(Locked):
    """Changes are on hold until the owner has looked at them."""


def ext_of(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name[1:] else ""


def entropy(data: bytes) -> float:
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in Counter(data).values()) if n else 0.0


def looks_encrypted(path: str, head: bytes) -> bool:
    """The name promises a known format, and the content is noise instead."""
    if len(head) < 512 or entropy(head) < 7.2:
        return False
    ext = ext_of(path)
    if ext in MAGIC:
        at, sig = MAGIC[ext]
        return head[at:at + len(sig)] != sig
    return ext in PLAIN


def suspicious_rename(src: str, dst: str) -> bool:
    """report.docx becomes report.docx.locked, or report.xyz."""
    old, new = ext_of(src), ext_of(dst)
    return old in KNOWN and new not in KNOWN and new not in ("", "tmp", "bak", "old", "part")


def secret_in(path: str, head: bytes) -> str | None:
    name = path.rsplit("/", 1)[-1]
    for pattern, what in SECRET_TEXT:
        if pattern.search(head):
            return what
    if SECRET_NAMES.match(name) and not TEMPLATES.search(name):
        return "a file with credentials"
    return None


async def sampled(source: AsyncIterator[bytes], head: bytearray) -> AsyncIterator[bytes]:
    """Pass a stream through, keeping a copy of its beginning."""
    async for chunk in source:
        if len(head) < SAMPLE:
            head += chunk[:SAMPLE - len(head)]
        yield chunk


class Surge:
    """Counts suspicious changes to existing files. Reaching LIMIT means: stop everything and ask."""

    def __init__(self, now=time.time):
        self._now = now
        self.events: list[dict] = []

    def add(self, node_id: str, was: str, version: str | None = None) -> bool:
        now = self._now()
        self.events = [e for e in self.events if e["at"] > now - WINDOW]
        self.events.append({"at": now, "id": node_id, "was": was, "version": version})
        return len({e["id"] for e in self.events}) >= LIMIT
