"""Encryption: a passphrase-wrapped master key, and authenticated frames that can be read at random.

A sealed part is a run of frames of exactly BLOCK bytes (the last may be shorter), each one
AES-256-GCM over PAYLOAD bytes of plaintext. BLOCK is also the unit Telegram transfers, so reading
any byte of a file costs one block and every block is verified before use. Each part has its own key,
derived from the master key and a random salt; the nonce is the frame number plus a "last frame" flag,
which makes reordering, swapping and truncation detectable.
"""

import base64
import hashlib
import os
import time
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

BLOCK = 512 * 1024
TAG = 16
PAYLOAD = BLOCK - TAG
MIN_PASSPHRASE = 8
SCRYPT = {"n": 1 << 16, "r": 8, "p": 1, "maxmem": 128 * 1024 * 1024, "dklen": 32}


class WrongPassphrase(ValueError):
    pass


class Tampered(OSError):
    pass


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def unb64(text: str) -> bytes:
    return base64.b64decode(text)


# ---------------------------------------------------------------- vault

def key_id(master: bytes) -> str:
    return hashlib.sha256(b"vaultmesh/key-id\0" + master).hexdigest()[:16]


def _stretch(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(unicodedata.normalize("NFC", passphrase).encode(), salt=salt, **SCRYPT)


def wrap(master: bytes, passphrase: str) -> dict:
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"Use at least {MIN_PASSPHRASE} characters for the passphrase.")
    salt, nonce = os.urandom(16), os.urandom(12)
    box = AESGCM(_stretch(passphrase, salt)).encrypt(nonce, master, b"vaultmesh/vault/1")
    return {"v": 1, "id": key_id(master), "salt": b64(salt), "nonce": b64(nonce), "box": b64(box),
            "at": int(time.time())}


def unwrap(vault: dict, passphrase: str) -> bytes:
    try:
        return AESGCM(_stretch(passphrase, unb64(vault["salt"]))).decrypt(
            unb64(vault["nonce"]), unb64(vault["box"]), b"vaultmesh/vault/1")
    except InvalidTag:
        raise WrongPassphrase("That passphrase does not open this vault.") from None


def keep_old(master: bytes, old: bytes) -> dict:
    """An earlier master key, readable with the current one."""
    nonce = os.urandom(12)
    return {"id": key_id(old), "nonce": b64(nonce), "box": b64(AESGCM(_ring(master)).encrypt(nonce, old, b"vaultmesh/old-key/1"))}


def old_key(master: bytes, kept: dict) -> bytes:
    return AESGCM(_ring(master)).decrypt(unb64(kept["nonce"]), unb64(kept["box"]), b"vaultmesh/old-key/1")


def _ring(master: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, None, b"vaultmesh/ring/1").derive(master)


def recovery_key(master: bytes) -> tuple[str, dict]:
    """A random key that opens the vault without the passphrase: what the owner writes down, and what is stored."""
    raw, nonce = os.urandom(20), os.urandom(12)
    text = base64.b32encode(raw).decode()
    box = AESGCM(_recovery(raw)).encrypt(nonce, master, b"vaultmesh/recovery/1")
    return "-".join(text[i:i + 4] for i in range(0, 32, 4)), {"nonce": b64(nonce), "box": b64(box), "at": int(time.time())}


def _recovery(raw: bytes) -> bytes:
    return HKDF(hashes.SHA256(), 32, None, b"vaultmesh/recovery/1").derive(raw)


def recover(vault: dict, text: str) -> bytes:
    if "recovery" not in vault:
        raise WrongPassphrase("No recovery key was made for this vault.")
    clean = "".join(c for c in text.upper().replace("0", "O").replace("1", "I").replace("8", "B") if c.isalnum())
    try:
        raw = base64.b32decode(clean)
        return AESGCM(_recovery(raw)).decrypt(unb64(vault["recovery"]["nonce"]), unb64(vault["recovery"]["box"]),
                                              b"vaultmesh/recovery/1")
    except (InvalidTag, ValueError):
        raise WrongPassphrase("That recovery key does not open this vault.") from None


# ---------------------------------------------------------------- frames

def sealed_size(size: int) -> int:
    return size + max(1, -(-size // PAYLOAD)) * TAG


def padded_size(size: int) -> int:
    """Padmé: hides the exact size while adding at most 12 % (under 2 % for files near 2 GB)."""
    if size < 2:
        return size
    e = size.bit_length() - 1
    mask = (1 << (e - e.bit_length())) - 1
    return (size + mask) & ~mask


def _part_key(master: bytes, salt: bytes) -> AESGCM:
    return AESGCM(HKDF(hashes.SHA256(), 32, salt, b"vaultmesh/part/1").derive(master))


def _nonce(index: int, last: bool) -> bytes:
    return index.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


class Sealer:
    """Turns a stream of plaintext into frames. The final frame only leaves with finish()."""

    def __init__(self, master: bytes):
        self.salt = os.urandom(16)
        self._aead = _part_key(master, self.salt)
        self._buf = bytearray()
        self._index = 0
        self.plain = 0
        self.stored = 0

    def feed(self, data: bytes) -> list[bytes]:
        self._buf += data
        self.plain += len(data)
        out = []
        while len(self._buf) > PAYLOAD:
            out.append(self._frame(PAYLOAD, False))
        return out

    def finish(self) -> list[bytes]:
        """Last frame, then random padding up to the Padmé size."""
        out = [self._frame(len(self._buf), True)]
        pad = padded_size(self.stored) - self.stored
        self.stored += pad
        while pad:
            n = min(pad, BLOCK)
            out.append(os.urandom(n))
            pad -= n
        return out

    def _frame(self, n: int, last: bool) -> bytes:
        plain = bytes(self._buf[:n])
        del self._buf[:n]
        frame = self._aead.encrypt(_nonce(self._index, last), plain, None)
        self._index += 1
        self.stored += len(frame)
        return frame


class Opener:
    def __init__(self, master: bytes, salt: bytes, size: int):
        self._aead = _part_key(master, salt)
        self._size = size
        self._last = max(0, (size - 1) // PAYLOAD)

    def open(self, index: int, block: bytes) -> bytes:
        last = index == self._last
        if last:
            block = block[: self._size - index * PAYLOAD + TAG]
        try:
            return self._aead.decrypt(_nonce(index, last), block, None)
        except InvalidTag:
            raise Tampered("Stored data failed its integrity check.") from None


# ---------------------------------------------------------------- notes (captions of sealed messages)

def _note_key(master: bytes) -> AESGCM:
    return AESGCM(HKDF(hashes.SHA256(), 32, None, b"vaultmesh/note/1").derive(master))


def seal_note(master: bytes, data: bytes) -> str:
    nonce = os.urandom(12)
    return b64(nonce + _note_key(master).encrypt(nonce, data, None))


def open_note(master: bytes, text: str) -> bytes | None:
    """None when it is not a note of this key."""
    try:
        raw = base64.b64decode(text, validate=True)
        return _note_key(master).decrypt(raw[:12], raw[12:], None)
    except (InvalidTag, ValueError):
        return None


# ---------------------------------------------------------------- small blobs (manifest snapshots)

def seal_blob(master: bytes, data: bytes) -> bytes:
    sealer = Sealer(master)
    frames = sealer.feed(data) + sealer.finish()
    return sealer.salt + len(data).to_bytes(8, "big") + b"".join(frames)


def open_blob(master: bytes, blob: bytes) -> bytes:
    salt, size, body = blob[:16], int.from_bytes(blob[16:24], "big"), blob[24:]
    opener = Opener(master, salt, size)
    count = max(1, -(-size // PAYLOAD))
    return b"".join(opener.open(i, body[i * BLOCK:(i + 1) * BLOCK]) for i in range(count))
