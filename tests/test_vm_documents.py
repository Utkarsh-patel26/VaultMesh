import io
import json
import tarfile
import zipfile

import pytest

from vaultmesh import documents as d


def zipped(files):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return f


def tar(name):
    f = io.BytesIO()
    with tarfile.open(fileobj=f, mode="w:gz") as archive:
        entry = tarfile.TarInfo(name)
        entry.size = 1
        archive.addfile(entry, io.BytesIO(b"x"))
    return f


def test_text():
    para = '<w:p xmlns:w="word"><w:t>Hello</w:t><w:t> world</w:t></w:p>'
    assert d.preview(zipped({"word/document.xml": para}), "docx") == {"text": "Hello world"}
    slides = {"ppt/slides/slide10.xml": para, "ppt/slides/slide2.xml": "<p><t>First</t></p>"}
    assert d.preview(zipped(slides), "pptx")["text"] == "First\nHello world"
    page = "<head>ignore</head><script>hide()</script><p>Hi &amp; bye</p>"
    assert d.preview(zipped({"a.xhtml": page}), "epub") == {"text": "Hi & bye"}


def test_tables():
    sheet = "xl/worksheets/sheet1.xml"
    row = '<row><c t="s"><v>0</v></c><c r="C1"><v>2</v></c><c t="inlineStr"><t>B</t></c></row>'
    book = zipped({"xl/sharedStrings.xml": "<si><t>A</t></si>", sheet: row})
    assert d.preview(book, "xlsx")["tables"][sheet] == [["A", "", "2", "B"]]
    assert d.preview(io.BytesIO(b'a,"b,c"'), "csv")["tables"]["csv"] == [["a", "b,c"]]


def test_spine():
    files = {"META-INF/container.xml": '<rootfile full-path="O/book.opf"/>',
             "O/book.opf": '<p><item id="x" href="b.xhtml"/><itemref idref="x"/></p>',
             "O/b.xhtml": "Read me", "O/a.xhtml": "Index"}
    assert d.preview(zipped(files), "epub")["text"] == "Read me"


@pytest.mark.parametrize("file", [tar("a"), zipped({"a": b"x"})])
def test_archives(file):
    assert d.members(file) == [{"name": "a", "size": 1}]
    assert json.loads(json.dumps(d.read_member(file, "a")))["base64"] == "eA=="


@pytest.mark.parametrize("file", [tar("../a"), zipped({"../b": ""}), zipped({"a": b"0" * 500000}),
                                  zipped({str(i): "" for i in range(d.COUNT + 1)}),
                                  zipped({"a/" * (d.DEPTH + 1) + "a": ""})])
def test_bad_archive(file):
    with pytest.raises(ValueError):
        d.members(file)
        d.read_member(file, "a")  # listing reads nothing, so a bomb is refused here


@pytest.mark.parametrize("text", ['<!DOCTYPE p [<!ENTITY x "hi">]><p>&x;</p>', "<p>" * (d.DEPTH + 1) + "</p>" * (d.DEPTH + 1)])
def test_bad_xml(text):
    with pytest.raises(ValueError):
        d.preview(zipped({"word/document.xml": text}), "docx")
