"""Bounded previews. Reject unsupported or unsafe archives instead of extracting them."""

import base64
import csv
import gzip
import io
import re
import tarfile
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET

LIMIT = 64 << 20
MEMBER = 4 << 20
COUNT = 5000
DEPTH = 64
CELLS = 50000


def _require(condition):
    if not condition:
        raise ValueError("File is unsafe or too complex to preview")


def _input(file, limit):
    file.seek(0)
    data = file.read(limit + 1)
    _require(len(data) <= limit)
    return data


def _path(name):
    path = PurePosixPath(name)
    _require(name and not path.is_absolute() and ".." not in path.parts and len(path.parts) <= DEPTH
             and not any(c in name for c in ("\\", ":", "\x00")) and len(name) <= 1024)


def _archive(file, wanted=lambda name: True, sizes=None):
    """Contents of the wanted members only: an Office file may hold large pictures next to its text."""
    data = _input(file, LIMIT)
    result, seen = {}, set()
    total = 0

    def check(i, name, size):
        nonlocal total
        _path(name)
        _require(i < COUNT and name not in seen and size >= 0)
        seen.add(name)
        if sizes is not None:
            sizes[name] = size
        if not wanted(name):
            return False
        total += size
        _require(size <= MEMBER and total <= LIMIT)
        return True

    if data.startswith(b"PK"):
        # Bound central directory allocation before ZipFile creates its ZipInfo list.
        _require(data.count(b"PK\x01\x02") <= COUNT)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for i, entry in enumerate(z.infolist()):
                name = entry.orig_filename
                if not check(i, name, entry.file_size) or entry.is_dir():
                    if entry.is_dir() and sizes is not None:
                        sizes.pop(name, None)
                    continue
                _require(entry.compress_type in (0, 8) and not entry.flag_bits & 1
                         and entry.file_size <= max(65536, entry.compress_size * 200))
                result[name] = z.read(entry)
    else:
        if data.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
                data = gz.read(LIMIT + 1)
            _require(len(data) <= LIMIT)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as t:
            for i, entry in enumerate(t):
                use = check(i, entry.name, entry.size)
                _require(entry.isdir() or (entry.isfile() and entry.sparse is None))
                if entry.isdir() and sizes is not None:
                    sizes.pop(entry.name, None)
                if entry.isfile() and use:
                    result[entry.name] = t.extractfile(entry).read(MEMBER + 1)
    return result


def members(file):
    sizes = {}
    _archive(file, lambda name: False, sizes)
    return [{"name": n, "size": size} for n, size in sizes.items()]


def read_member(file, name):
    _path(name)
    return {"name": name, "base64": base64.b64encode(_archive(file, lambda n: n == name)[name]).decode("ascii")}


def _xml(data):
    text = data.decode("utf-8-sig")
    _require("<!DOCTYPE" not in text and "<!ENTITY" not in text and "\x00" not in text)
    parser = ET.XMLPullParser(["start", "end"])
    depth = nodes = 0
    for start in range(0, len(text), 8192):
        parser.feed(text[start:start + 8192])
        for event, node in parser.read_events():
            if event == "start":
                if not nodes:
                    root = node
                nodes += 1
                depth += 1
                _require(depth <= DEPTH and nodes <= CELLS and len(node.tag) <= 512)
                node.tag = node.tag.split("}")[-1]
            else:
                depth -= 1
    parser.close()
    return root


def _text(node):
    return "".join(t.text or "" for t in node.iter("t"))


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag not in {"br", "img", "hr", "link", "meta", "input", "source", "wbr"}:
            self.depth += 1
            _require(self.depth <= DEPTH)
        self.hidden += tag in {"style", "script", "head"}

    def handle_endtag(self, tag):
        self.depth = max(0, self.depth - 1)
        if tag in {"style", "script", "head"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        if not self.hidden and data.strip():
            self.parts.append(data.strip())
            _require(len(self.parts) <= CELLS)


def _tables(files):
    shared = []
    if "xl/sharedStrings.xml" in files:
        shared = [_text(si) for si in _xml(files["xl/sharedStrings.xml"]).iter("si")]
    tables = {}
    cells = chars = 0
    for name in sorted(files):
        if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
            continue
        rows = tables[name] = []
        for row in _xml(files[name]).iter("row"):
            values = []
            for c in row.findall("c"):
                ref = re.fullmatch(r"([A-Z]{1,3})\d+", c.get("r", ""))
                if ref:
                    col = 0
                    for letter in ref[1]:
                        col = col * 26 + ord(letter) - 64
                    _require(len(values) < col <= 16384)
                    values.extend([""] * (col - len(values) - 1))
                value = c.findtext("v", "")
                if c.get("t") == "s":
                    _require(value.isdecimal() and int(value) < len(shared))
                    value = shared[int(value)]
                elif c.get("t") == "inlineStr":
                    value = _text(c)
                chars += len(value)
                _require(chars <= MEMBER)
                values.append(value)
            cells += len(values) + 1
            _require(cells <= CELLS)
            rows.append(values)
    return tables


def _chapters(files):
    container = files.get("META-INF/container.xml")
    if container is None:
        return sorted(n for n in files if n.lower().endswith((".html", ".xhtml", ".htm")))
    path = next(_xml(container).iter("rootfile")).attrib["full-path"]
    _path(path)
    package = _xml(files[path])
    items = {i.attrib["id"]: i.attrib["href"] for i in package.iter("item")}
    parts = []
    for ref in package.iter("itemref"):
        href = unquote(items[ref.attrib["idref"]])
        _path(href)
        chapter = str(PurePosixPath(path).parent / href)
        if chapter not in parts:
            parts.append(chapter)
            _require(len(parts) <= COUNT)
    return parts


def preview(file, kind):
    kind = kind.lower().lstrip(".")
    if kind == "csv":
        rows = []
        cells = 0
        for row in csv.reader(io.StringIO(_input(file, MEMBER).decode("utf-8-sig"), newline="")):
            cells += len(row) + 1
            _require(cells <= CELLS)
            rows.append(row)
        return {"tables": {"csv": rows}}
    if kind in {"zip", "tar", "tgz", "tar.gz"}:
        return {"members": members(file)}
    files = _archive(file, lambda n: n.lower().endswith((".xml", ".rels", ".opf", ".html", ".xhtml", ".htm")) and "/media/" not in n)
    if kind == "xlsx":
        return {"tables": _tables(files)}
    if kind == "docx":
        parts = ["word/document.xml"]
    elif kind == "pptx":
        parts = sorted((n for n in files if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                       key=lambda n: int(n[16:-4]))
    elif kind == "epub":
        parts = _chapters(files)
    else:
        raise ValueError("Unsupported preview format")
    lines = []
    length = 0
    for name in parts:
        if kind == "epub":
            page = _Page()
            page.feed(files[name].decode("utf-8-sig"))
            page.close()
            lines.append("\n".join(page.parts))
        else:
            fragments = []
            for node in _xml(files[name]).iter():
                if node.tag == "p" and fragments:
                    fragments.append("\n")
                elif node.tag == "t" and node.text:
                    fragments.append(node.text)
            lines.append("".join(fragments))
        length += len(lines[-1]) + 1
        _require(length <= MEMBER)
    return {"text": "\n".join(lines)}
