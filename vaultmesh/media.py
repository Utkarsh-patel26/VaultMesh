"""Subtitles inside films, read with the FFmpeg libraries (PyAV). MP4 keeps an index, so little is downloaded; MKV mixes
subtitles with the picture, so the whole film passes through once. Results are kept, encrypted, in the cache folder."""

import hashlib
import json
import os
import re
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TEXT = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
LANGUAGES = {"eng": "English", "hin": "Hindi", "spa": "Spanish", "fre": "French", "fra": "French", "ger": "German", "deu": "German",
             "ita": "Italian", "por": "Portuguese", "rus": "Russian", "jpn": "Japanese", "kor": "Korean", "chi": "Chinese",
             "zho": "Chinese", "ara": "Arabic", "tam": "Tamil", "tel": "Telugu", "ben": "Bengali", "mar": "Marathi", "urd": "Urdu"}


def available() -> bool:
    try:
        import av  # noqa: F401
        return True
    except ImportError:
        return False


def tracks(file) -> dict:
    """What a film contains. Reads only its beginning, or its index."""
    import av
    with av.open(file, "r") as c:
        def about(s) -> dict:
            lang = s.metadata.get("language", "")
            title = s.metadata.get("title") or LANGUAGES.get(lang, "" if lang == "und" else lang)
            return {"index": s.index, "codec": s.codec_context.name if s.codec_context else "", "label": title or f"Track {s.index}", "language": lang}
        return {"video": [about(s) | {"width": s.codec_context.width, "height": s.codec_context.height} for s in c.streams.video],
                "audio": [about(s) for s in c.streams.audio],
                "subtitles": [a | {"text": a["codec"] in TEXT} for s in c.streams.subtitles for a in (about(s),)],
                "quick": "mp4" in c.format.name, "seconds": (c.duration or 0) / av.time_base}


def _clean(raw: bytes, codec: str) -> str:
    if codec == "mov_text":
        raw = raw[2:2 + int.from_bytes(raw[:2], "big")]
    text = raw.decode("utf-8", "replace").strip("\0")
    if codec in ("ass", "ssa"):
        text = text.split(",", 8)[-1]
        text = re.sub(r"\{[^}]*\}", "", text).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    text = re.sub(r"</?(?!/?[ibu]>)[^>]*>", "", text)
    return re.sub(r"\n{2,}", "\n", text.strip()).replace("-->", "->")


def _stamp(t: float) -> str:
    return f"{int(t // 3600):02}:{int(t // 60 % 60):02}:{t % 60:06.3f}"


def subtitles(file, wanted: list[int], stop=lambda: False) -> dict[int, str]:
    """WebVTT text of the wanted streams."""
    import av
    out: dict[int, list] = {i: [] for i in wanted}
    with av.open(file, "r") as c:
        streams = [s for s in c.streams.subtitles if s.index in out]
        for p in c.demux(streams):
            if stop():
                raise InterruptedError
            if p.size and p.pts is not None and (text := _clean(bytes(p), p.stream.codec_context.name)):
                at = float(p.pts * p.time_base)
                out[p.stream.index].append((at, at + float((p.duration or 0) * p.time_base or 3), text))
    return {i: "WEBVTT\n\n" + "".join(f"{_stamp(a)} --> {_stamp(b)}\n{t}\n\n" for a, b, t in sorted(rows)) for i, rows in out.items()}


class Shelf:
    """Small results worth keeping, encrypted for this computer."""

    def __init__(self, folder: Path, key: bytes):
        self.folder, self._box = folder, AESGCM(key)

    def _file(self, name: str) -> Path:
        return self.folder / (hashlib.sha256(name.encode()).hexdigest()[:32] + ".box")

    def get(self, name: str):
        try:
            raw = self._file(name).read_bytes()
            return json.loads(self._box.decrypt(raw[:12], raw[12:], name.encode()))
        except (OSError, InvalidTag, ValueError):
            return None

    def clear(self) -> None:
        for f in self.folder.glob("*.box"):
            f.unlink(missing_ok=True)

    def put(self, name: str, value) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        nonce = os.urandom(12)
        self._file(name).write_bytes(nonce + self._box.encrypt(nonce, json.dumps(value).encode(), name.encode()))
