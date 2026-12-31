"""Natural order for bounded CBZ and uncompressed CBT archives."""

import re
import tarfile
import zipfile
from pathlib import PurePosixPath

MAX_PAGE = 24 << 20
MAX_ARCHIVE = 512 << 20
COUNT = 3000


def _order(name):
    return [int(s) if s.isdecimal() else s.casefold() for s in re.split(r"(\d+)", name)]


def _scan(file, wanted):
    file.seek(0, 2)
    if file.tell() > MAX_ARCHIVE:
        raise ValueError("Comic too large")
    file.seek(0)
    zipped = file.read(2) == b"PK"
    file.seek(0)
    if zipped:
        # Refuse oversized central directories before building the member list.
        file.seek(0, 2)
        file.seek(max(0, file.tell() - 65557))
        tail = file.read()
        pos = tail.rfind(b"PK\x05\x06")
        if (pos < 0 or int.from_bytes(tail[pos + 10:pos + 12], "little") > COUNT
                or int.from_bytes(tail[pos + 12:pos + 16], "little") > 2 << 20):
            raise ValueError("Invalid ZIP directory")
        file.seek(0)
    pages = {}
    total = 0
    with (zipfile.ZipFile(file) if zipped else tarfile.open(fileobj=file, mode="r:")) as archive:
        for i, item in enumerate(archive.infolist() if zipped else archive):
            name = item.orig_filename if zipped else item.name
            path = PurePosixPath(name)
            size = item.file_size if zipped else item.size
            total += size
            if (i >= COUNT or len(name) > 512 or len(path.parts) > 16 or path.is_absolute()
                    or ".." in path.parts or any(c in name for c in "\\:\x00") or name in pages
                    or not 0 <= size <= MAX_PAGE or total > MAX_ARCHIVE):
                raise ValueError("Unsafe comic entry")
            if zipped:
                if item.compress_type not in (0, 8) or size > max(65536, 200 * item.compress_size):
                    raise ValueError("Unsafe compression")
                if item.is_dir():
                    continue
            elif item.isdir():
                continue
            elif not item.isfile() or item.sparse is not None:
                raise ValueError("Unsupported TAR entry")
            if path.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"}:
                pages[name] = item
        if wanted is None:
            return sorted(pages, key=_order)
        item = pages[wanted]
        with (archive.open(item) if zipped else archive.extractfile(item)) as stream:
            return stream.read(MAX_PAGE)


def pages(file):
    return _scan(file, None)


def page(file, name):
    return _scan(file, name)
