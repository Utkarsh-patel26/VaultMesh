"""Looking inside files, tags, saved searches, playlists, renaming many, and how the space is used."""

import io
import random

import pytest
from conftest import stream
from PIL import Image


async def put(e, path, data):
    return await e.receive(path, stream(data), len(data))


def photo(seed=1, side=400, quality=90, **exif):
    im = Image.effect_mandelbrot((side, side), (-2 + seed / 10, -1, .5, 1), 60).convert("RGB")
    tags = Image.Exif()
    for k, v in exif.items():
        tags[{"date": 306, "make": 271, "model": 272}[k]] = v
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality, exif=tags)
    return out.getvalue()


def names(e, q):
    return sorted(n.name for n in e.manifest.search(q))


async def test_words_and_photos_are_found_only_when_asked(boat):
    import zipfile
    e = await boat()
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("tax/invoice-2024.pdf", "x")
    await put(e, "/old.zip", f.getvalue())
    await put(e, "/letter.txt", b"The rent contract for the garden flat")
    await put(e, "/a.jpg", photo(date="2026:05:04 10:00:00", make="Google", model="Pixel 9"))
    await put(e, "/broken.jpg", b"not a picture")
    await e.library.tend()
    assert not e.library.facts() and not names(e, "text:rent")
    await e.configure({"read_files": True})
    await e.library.tend()
    assert e.library.left == 0
    assert names(e, 'text:"garden contract"') == ["letter.txt"] and names(e, "text:invoice") == ["old.zip"]
    assert names(e, "taken:2026-05") == names(e, "camera:pixel") == ["a.jpg"] and not names(e, "taken:2025")
    assert names(e, 'text:"\\" OR *"') == names(e, "text:nothing") == []
    # a rename does not read again, a change does, a deletion forgets
    read = []
    was = e.library._bytes
    e.library._bytes = lambda n, limit: read.append(n.name) or was(n, limit)
    e.manifest.move("/letter.txt", "/post.txt")
    await e.library.tend()
    assert not read and names(e, "text:garden") == ["post.txt"]
    await put(e, "/post.txt", b"Something else entirely")
    await e.library.tend()
    assert read == ["post.txt"] and not names(e, "text:garden") and names(e, "text:entirely")
    e.manifest.remove("/post.txt")
    await e.library.tend()
    assert not e.library.with_text("entirely")
    await e.configure({"read_files": False})
    assert not e.library.facts() and not e.library.with_text("invoice")


async def test_photos_that_look_alike(boat):
    e = await boat()
    await e.configure({"read_files": True})
    await put(e, "/big.jpg", photo(1, 600))
    await put(e, "/small.jpg", photo(1, 200, 60))
    r = random.Random(4)
    noise = Image.frombytes("RGB", (64, 64), r.randbytes(64 * 64 * 3)).resize((300, 300))
    out = io.BytesIO()
    noise.save(out, "PNG")
    await put(e, "/other.png", out.getvalue())
    await e.library.tend()
    assert [[n.name for n in g] for g in e.library.alike()] == [["big.jpg", "small.jpg"]]
    small = await e.library.thumb(e.manifest.find("/other.png"))
    assert Image.open(io.BytesIO(small)).size == (300, 300) and Image.open(io.BytesIO(small)).format == "JPEG"
    with pytest.raises(ValueError):
        await e.library.thumb(await put(e, "/bad.jpg", b"nonsense"))


async def test_tags_searches_and_playlists_travel(boat):
    a = await boat("a")
    n = await put(a, "/song.mp3", b"la")
    await put(a, "/other.mp3", b"lo")
    a.library.tag([n], ["Road trip", "road TRIP", " "], [])
    assert names(a, 'tag:"road trip"') == ["song.mp3"]
    a.library.keep_search(None, "Trip", 'tag:"road trip"')
    a.library.playlist(None, "Drive", [n.id])
    with pytest.raises(ValueError):
        a.library.keep_search(None, "Bad", "size>lots")
    a.manifest.move("/song.mp3", "/renamed.mp3")
    b = await boat("b")
    b.manifest.merge(a.manifest.export())
    assert names(b, 'tag:"road trip"') == ["renamed.mp3"]
    s = b.state()
    assert s["searches"][0]["name"] == "Trip" and s["playlists"][0]["count"] == 1
    b.library.tag([b.manifest.find("/renamed.mp3")], [], ["ROAD TRIP"])
    assert not names(b, 'tag:"road trip"')
    b.library.playlist(s["playlists"][0]["id"], "", None)
    assert not b.state()["playlists"]


async def test_rename_many(boat):
    e = await boat()
    for x in ("IMG_1.jpg", "IMG_2.jpg", "x.txt"):
        await put(e, f"/p/{x}", x.encode())
    paths = ["/p/IMG_1.jpg", "/p/IMG_2.jpg"]
    rule = {"kind": "replace", "find": "IMG", "replace": "Goa"}
    assert [r["new"] for r in e.library.rename(paths, rule, False)] == ["Goa_1.jpg", "Goa_2.jpg"]
    assert e.manifest.find("/p/IMG_1.jpg")
    e.library.rename(paths, rule, True)
    assert sorted(n.name for n in e.manifest.children(e.manifest.find("/p").id)) == ["Goa_1.jpg", "Goa_2.jpg", "x.txt"]
    # names exchanged between two files
    one = e.manifest.find("/p/Goa_1.jpg").id
    e.library.rename(["/p/Goa_1.jpg", "/p/Goa_2.jpg"], {"kind": "regex", "find": r"Goa_(1)?(2)?", "replace": lambda m: "Goa_2" if m[1] else "Goa_1"}, True)
    assert e.manifest.find("/p/Goa_2.jpg").id == one and len(e.manifest.files()) == 3 and not e.manifest.trash()
    for bad in ({"kind": "regex", "find": "("}, {"kind": "regex", "find": ".*", "replace": "same"}, {"kind": "regex", "find": "Goa_1", "replace": "a/b"}):
        with pytest.raises(ValueError):
            e.library.rename(["/p/Goa_1.jpg", "/p/Goa_2.jpg"], bad, True)
    assert e.manifest.find("/p/Goa_1.jpg")


async def test_related_and_space(boat):
    e = await boat()
    data = random.Random(1).randbytes(2_000_000)
    film = await put(e, "/v/Himalaya.mp4", data)
    await put(e, "/v/Himalaya.en.srt", b"1")
    await put(e, "/copy.mp4", data)
    assert {n.name: why for n, why in e.library.related(film)} == {"Himalaya.en.srt": "same name", "copy.mp4": "same contents"}
    x = e.library.efficiency()
    assert x["live"] == 4_000_001 and x["shared"] == pytest.approx(2_000_000, abs=3000) and x["stored"] < 2_010_000 and x["older"] == 0
    await e.vault_create("a long passphrase")
    await put(e, "/log.txt", b"the same line again\n" * 60_000)
    assert e.library.efficiency()["compressed"] > 1_000_000


async def test_signing_out_forgets_what_was_read(boat):
    e = await boat()
    await e.configure({"read_files": True})
    await put(e, "/letter.txt", b"The rent contract")
    await e.library.tend()
    assert e.library.with_text("rent")
    await e.sign_out()
    assert not e.library.with_text("rent") and not e.library.facts()
