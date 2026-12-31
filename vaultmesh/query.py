"""Search with filters: `trip kind:photos size>5mb after:2026-01-01 sealed:no in:/Holidays`."""

import re
from collections.abc import Callable
from datetime import datetime

KINDS = {
    "photos": "jpg jpeg png gif webp bmp heic heif tif tiff svg ico raw cr2 nef dng psd",
    "videos": "mp4 mkv avi mov wmv flv webm m4v 3gp ts mts mpg mpeg vob",
    "music": "mp3 wav flac aac ogg oga opus m4a wma aif aiff mid",
    "documents": "pdf doc docx xls xlsx ppt pptx txt rtf odt ods odp csv epub mobi md json xml html srt log",
    "programs": "exe msi msix apk aab dmg pkg deb rpm appimage bat cmd ps1 jar sh py js",
    "archives": "zip rar 7z tar gz tgz bz2 xz zst iso img cab",
}
UNITS = {"": 1, "b": 1, "kb": 1 << 10, "mb": 1 << 20, "gb": 1 << 30, "tb": 1 << 40}
_FILTER = re.compile(r"(?<!\S)(size[<>]|(?:kind|ext|after|before|sealed|in|tag|text|taken|camera):)(\"[^\"]*\"|\S+)", re.I)


VIEWS = ("recent", "frequent", "forgotten")


def view_of(text: str) -> tuple[str, str | None]:
    """`is:recent`, `is:frequent` and `is:forgotten` choose and order files by when they were opened here."""
    m = re.search(r"(?<!\S)is:(\S+)", text, re.I)
    if not m:
        return text, None
    if m[1].lower() not in VIEWS:
        raise ValueError(f"Write is: with one of {', '.join(VIEWS)}.")
    return text[:m.start()] + text[m.end():], m[1].lower()


def parse(text: str, lookup=None) -> tuple[str, list[Callable]]:
    """Split a query into plain words and tests taking (node, path). Bad values raise ValueError. `lookup` knows tags and what
    files contain (library.py)."""
    tests: list[Callable] = []

    def one(m: re.Match) -> str:
        key, value = m[1].lower(), m[2].strip('"')
        if key.startswith("size"):
            num = re.fullmatch(r"(\d+(?:\.\d+)?)([kmgt]?b)?", value.lower())
            if not num:
                raise ValueError(f"Write sizes like size>10mb, not {m[0]}.")
            limit = float(num[1]) * UNITS[num[2] or ""]
            tests.append((lambda n, p: not n.is_dir and n.size > limit) if key[-1] == ">" else
                         (lambda n, p: not n.is_dir and n.size < limit))
        elif key in ("after:", "before:"):
            try:
                at = datetime.strptime(value, "%Y-%m-%d").timestamp()
            except ValueError:
                raise ValueError(f"Write dates like {key}2026-01-31.") from None
            tests.append((lambda n, p: n.mtime >= at) if key == "after:" else (lambda n, p: n.mtime < at))
        elif key in ("kind:", "ext:"):
            if key == "kind:" and value.lower() not in KINDS:
                raise ValueError(f"Kinds are {', '.join(KINDS)}.")
            exts = set(KINDS[value.lower()].split() if key == "kind:" else value.lower().replace(".", "").split(","))
            tests.append(lambda n, p: not n.is_dir and "." in n.name and n.name.rsplit(".", 1)[-1].lower() in exts)
        elif key in ("tag:", "text:", "taken:", "camera:"):
            if lookup is None:
                raise ValueError(f"{key} is not available here.")
            if key == "tag:":
                ids = lookup.tagged(value)
            elif key == "text:":
                ids = lookup.with_text(value)
            else:
                name, want = ("date", value.replace("-", ":")) if key == "taken:" else ("camera", value.lower())
                ids = {i for i, f in lookup.facts().items() if (got := str(f.get(name, "")).lower())
                       and (got.startswith(want) if name == "date" else want in got)}
            tests.append(lambda n, p: n.id in ids)
        elif key == "sealed:":
            want = value.lower() in ("yes", "true", "1")
            tests.append(lambda n, p: not n.is_dir and any("s" in x for x in n.parts) == want)
        else:
            top = "/" + value.strip("/").lower()
            tests.append(lambda n, p: p.lower().startswith(top.rstrip("/") + "/"))
        return ""

    return " ".join(_FILTER.sub(one, text).split()), tests
